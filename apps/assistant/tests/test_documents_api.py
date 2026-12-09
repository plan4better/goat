"""Files attached to a conversation: the upload route, a run that names its
files, and ``document_read``, which reads scanned text when it opens a page."""

import io
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient
from PIL import Image

from assistant.documents import attach
from assistant.documents.attach import MAX_DOCUMENTS_PER_CONVERSATION, OCR_BLOCK_LABEL
from assistant.repo import Repository
from assistant.runs.manager import RunManager
from assistant.tools.documents import DOCUMENT_READ, MAX_READ_CHARS, page_numbers
from assistant.tools.runtime import InputInvalid, execute
from assistant.tools.testing import fake_clients, tool_env
from tests.conftest import ApiFactory
from tests.test_documents_pdf import PLAN_SHEET, PLAN_TEXT, make_pdf
from tests.test_documents_sandbox import png_header

USER = UUID(int=1)
OTHER = UUID(int=2)


async def _conversation(client: AsyncClient) -> str:
    response = await client.post("/conversations", json={"origin_surface": "catalog"})
    assert response.status_code == 201, response.text
    conversation_id: str = response.json()["id"]
    return conversation_id


async def _attach(
    client: AsyncClient,
    conversation_id: str,
    data: bytes,
    name: str = "plan.pdf",
    media_type: str = "application/pdf",
) -> Any:
    return await client.post(
        f"/conversations/{conversation_id}/documents",
        files={"file": (name, data, media_type)},
    )


def _image(kind: str = "PNG", size: tuple[int, int] = (320, 200)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (0, 90, 160)).save(buffer, kind)
    return buffer.getvalue()


async def test_a_pdf_is_read_when_attached(api: ApiFactory, repo: Repository) -> None:
    async with api() as client:
        conversation_id = await _conversation(client)
        response = await _attach(
            client,
            conversation_id,
            make_pdf([PLAN_TEXT, "Begründung"]),
            "Bebauungsplan.pdf",
        )
        assert response.status_code == 201, response.text
        document = response.json()
        assert document["name"] == "Bebauungsplan.pdf"
        assert (
            document["page_count"],
            document["ocr_pages"],
            document["unread_pages"],
        ) == (
            2,
            0,
            0,
        )
        listed = (
            await client.get(f"/conversations/{conversation_id}/documents")
        ).json()
        assert [d["id"] for d in listed] == [document["id"]]
    stored = await repo.document_pages(UUID(conversation_id), UUID(document["id"]))
    assert stored is not None
    assert "Einzelhandelsbetriebe" in stored["pages"][0]["text"]


async def test_scanned_text_waits_for_an_answer_to_read_it(
    api: ApiFactory, repo: Repository, settings: Any
) -> None:
    # Attaching reads the text alone: a scanned page and the scanned columns
    # of a plan sheet are listed, no model is called and no usage recorded.
    async with api() as client:
        conversation_id = await _conversation(client)
        response = await _attach(
            client, conversation_id, make_pdf([PLAN_TEXT, None, PLAN_SHEET])
        )
    assert response.status_code == 201, response.text
    document = response.json()
    assert (
        document["scanned_pages"],
        document["ocr_pages"],
        document["unread_pages"],
    ) == (2, 0, 0)
    stored = await repo.document_pages(UUID(conversation_id), UUID(document["id"]))
    assert stored is not None
    assert stored["pages"][1]["scans"] == [None]
    assert len(stored["pages"][2]["scans"]) == 2
    assert stored["pages"][0]["scans"] == []
    rows = await repo.db.pool.fetch(f"SELECT 1 FROM {repo.db.t('usage')}")
    assert rows == []


class Reader:
    """A model reading scans: each its key's text, or none for ``failing``."""

    def __init__(self, failing: bool = False) -> None:
        self.failing = failing
        self.calls: list[list[tuple[int, bytes]]] = []

    async def __call__(self, scans: list[tuple[int, bytes]]) -> dict[int, str]:
        self.calls.append(scans)
        return {} if self.failing else {key: f"Gelesen {key}" for key, _ in scans}


async def test_reading_pages_reads_their_scans_once(repo: Repository) -> None:
    env, document = await _env_with(repo, [PLAN_TEXT, None, PLAN_SHEET])
    reader = Reader()
    env.read_scans = reader
    read = await execute(DOCUMENT_READ, env, {"document": document, "pages": "2-3"})
    # The scanned page, then the plan sheet's two columns, each as a PNG.
    assert [key for key, _ in reader.calls[0]] == [0, 1, 2]
    assert all(png.startswith(b"\x89PNG") for _, png in reader.calls[0])
    assert read["pages"][0] == {"page": 2, "text": "Gelesen 0", "ocr": True}
    assert read["pages"][1]["text"] == (
        "Planzeichnung\nLegende: MU Urbanes Gebiet, GRZ, GFZ, Baugrenze\n\n"
        f"{OCR_BLOCK_LABEL}\nGelesen 1\n\n{OCR_BLOCK_LABEL}\nGelesen 2"
    )
    # A result leaves out what is empty.
    assert "scanned_pages" not in read and "unread_pages" not in read
    # Stored with the file: read again, nothing goes to the model.
    again = await execute(DOCUMENT_READ, env, {"document": document, "pages": "2"})
    assert again["pages"][0]["text"] == "Gelesen 0" and len(reader.calls) == 1
    listed = await repo.list_documents(env.conversation_id)
    assert (listed[0]["scanned_pages"], listed[0]["ocr_pages"]) == (0, 2)


async def test_a_scan_not_read_is_tried_again_by_the_next_read(
    repo: Repository,
) -> None:
    env, document = await _env_with(repo, [PLAN_TEXT, None])
    env.read_scans = Reader(failing=True)
    failed = await execute(DOCUMENT_READ, env, {"document": document, "pages": "2"})
    assert failed["unread_pages"] == [2] and failed["scanned_pages"] == [2]
    assert "could not be read" in failed["note"]
    env.read_scans = Reader()
    read = await execute(DOCUMENT_READ, env, {"document": document, "pages": "2"})
    assert read["pages"][0]["text"] == "Gelesen 0"
    assert "unread_pages" not in read and "scanned_pages" not in read


async def test_a_read_reads_a_limited_number_of_scans(
    repo: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(attach, "MAX_OCR_SCANS", 1)
    env, document = await _env_with(repo, [None, None])
    env.read_scans = Reader()
    read = await execute(DOCUMENT_READ, env, {"document": document, "pages": "1-2"})
    assert [p["text"] for p in read["pages"]] == ["Gelesen 0", ""]
    assert read["scanned_pages"] == [2] and "Reading such a page" in read["note"]


async def test_without_a_model_scanned_text_stays_unread(repo: Repository) -> None:
    env, document = await _env_with(repo, [PLAN_TEXT, None])
    read = await execute(DOCUMENT_READ, env, {"document": document, "pages": "2"})
    assert read["scanned_pages"] == [2]
    assert "cannot be read here" in read["note"]


async def test_an_answer_reads_scans_with_its_model_and_records_their_usage(
    repo: Repository, settings: Any
) -> None:
    """Through the run machinery, with the test settings' model (Pydantic AI's
    TestModel) reading the scans: their tokens are a row of the answer's own,
    purpose ``ocr``."""
    from assistant.agent import build_agent
    from assistant.bus import InMemoryEventBus
    from assistant.context import parse_context
    from assistant.login import StaticLogin
    from assistant.tools.testing import ScriptedModel

    env, document = await _env_with(repo, [None] * 6)
    script = ScriptedModel([("document_read", {"document": document, "pages": "1-6"})])
    manager = RunManager(
        repo,
        InMemoryEventBus(),
        settings,
        owner="a",
        agent_factory=lambda model: build_agent(script.model),
        tool_services=fake_clients(),
    )
    run_id, _ = await manager.start_run(
        env.conversation_id,
        USER,
        "Was steht auf den Seiten?",
        parse_context(None),
        login=StaticLogin(None),
    )
    await manager.wait(run_id)
    listed = await repo.list_documents(env.conversation_id)
    assert (listed[0]["scanned_pages"], listed[0]["ocr_pages"]) == (0, 6)
    rows = await repo.db.pool.fetch(
        f"SELECT run_id, purpose FROM {repo.db.t('usage')} WHERE purpose = 'ocr'"
    )
    assert [(r["run_id"], r["purpose"]) for r in rows] == [(run_id, "ocr")]


async def test_a_file_with_too_many_pages_is_refused_not_cut(
    api: ApiFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(attach, "MAX_PAGES", 2)
    async with api() as client:
        conversation_id = await _conversation(client)
        fits = await _attach(client, conversation_id, make_pdf(["eins", "zwei"]))
        long = await _attach(
            client, conversation_id, make_pdf(["eins", "zwei", "drei"])
        )
    assert fits.status_code == 201, fits.text
    assert long.status_code == 413, long.text
    assert long.json()["detail"]["code"] == "document_too_long"


@pytest.mark.parametrize(
    ("data", "status", "code"),
    [
        (b"<html>no pdf</html>", 415, "document_unsupported"),
        (b"", 415, "document_unsupported"),
        # Images GOAT does not take, whatever the upload calls itself.
        (b"<svg xmlns='http://www.w3.org/2000/svg'/>", 415, "document_unsupported"),
        (_image("BMP"), 415, "document_unsupported"),
        (_image("TIFF"), 415, "document_unsupported"),
        (b"%PDF-1.7\nbroken", 422, "document_unreadable"),
        (b"\x89PNG\r\n\x1a\nbroken", 422, "document_unreadable"),
        (_image("JPEG")[:400], 422, "document_unreadable"),
        # 72 million pixels by its header: over the limit of 64.
        (png_header(9_000, 8_000), 413, "image_too_large"),
    ],
)
async def test_refused_files(
    api: ApiFactory, data: bytes, status: int, code: str
) -> None:
    async with api() as client:
        conversation_id = await _conversation(client)
        response = await _attach(client, conversation_id, data)
    assert response.status_code == status, response.text
    assert response.json()["detail"]["code"] == code


async def test_a_too_large_file_is_refused(
    api: ApiFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    from assistant.routers import documents

    monkeypatch.setattr(documents, "MAX_DOCUMENT_BYTES", 100)
    async with api() as client:
        conversation_id = await _conversation(client)
        response = await _attach(client, conversation_id, make_pdf([PLAN_TEXT]))
    assert response.status_code == 413
    assert response.json()["detail"]["code"] == "document_too_large"


class Body:
    """A multipart upload of ``size`` bytes, sent in chunks as it is read:
    ``sent`` counts the bytes the route has taken of it."""

    BOUNDARY = "goat-upload"

    def __init__(self, size: int, data: bytes = b"", chunk: int = 1024) -> None:
        self.data = data or b"%PDF-1.7\n" + b"0" * (size - 9)
        self.chunk = chunk
        self.sent = 0

    @property
    def headers(self) -> dict[str, str]:
        return {"content-type": f"multipart/form-data; boundary={self.BOUNDARY}"}

    async def __aiter__(self) -> Any:
        head = (
            f'--{self.BOUNDARY}\r\nContent-Disposition: form-data; name="file"; '
            'filename="plan.pdf"\r\nContent-Type: application/pdf\r\n\r\n'
        ).encode()
        tail = f"\r\n--{self.BOUNDARY}--\r\n".encode()
        whole = head + self.data + tail
        for start in range(0, len(whole), self.chunk):
            part = whole[start : start + self.chunk]
            self.sent += len(part)
            yield part


async def test_a_body_over_the_limit_is_refused_before_it_is_stored(
    api: ApiFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    from assistant.routers import documents

    monkeypatch.setattr(documents, "MAX_DOCUMENT_BYTES", 4096)
    monkeypatch.setattr(documents, "MULTIPART_ALLOWANCE", 1024, raising=False)
    async with api() as client:
        conversation_id = await _conversation(client)
        # Sent chunked (no Content-Length), and with one that is not true.
        for extra in ({}, {"content-length": "1000"}):
            body = Body(300 * 1024)
            response = await client.post(
                f"/conversations/{conversation_id}/documents",
                content=body,
                headers={**body.headers, **extra},
            )
            assert response.status_code == 413, response.text
            assert response.json()["detail"]["code"] == "document_too_large"
            # Read up to the limit and its allowance, and not further.
            assert body.sent <= 4096 + 1024 + body.chunk
        # A Content-Length over the limit is refused before anything is read.
        body = Body(300 * 1024)
        response = await client.post(
            f"/conversations/{conversation_id}/documents",
            content=body,
            headers={**body.headers, "content-length": str(300 * 1024 + 200)},
        )
        assert response.status_code == 413 and body.sent == 0
        assert (
            await client.get(f"/conversations/{conversation_id}/documents")
        ).json() == []


async def test_a_body_is_read_only_after_the_conversation_is_checked(
    api: ApiFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    from assistant.routers import documents

    monkeypatch.setattr(documents, "MAX_DOCUMENTS_PER_CONVERSATION", 1)
    async with api() as client:
        conversation_id = await _conversation(client)
        url = f"/conversations/{conversation_id}/documents"
        first = Body(0, make_pdf(["eins"]))
        response = await client.post(url, content=first, headers=first.headers)
        assert response.status_code == 201, response.text
        # The conversation holds as many files as it may.
        full = Body(0, make_pdf(["zwei"]))
        response = await client.post(url, content=full, headers=full.headers)
        assert response.status_code == 409 and full.sent == 0
        assert response.json()["detail"]["code"] == "too_many_documents"
    async with api(user=OTHER) as other:
        body = Body(0, make_pdf(["x"]))
        response = await other.post(url, content=body, headers=body.headers)
        assert response.status_code == 404 and body.sent == 0


async def test_an_upload_the_client_drops_is_a_bad_request() -> None:
    from fastapi import HTTPException
    from starlette.requests import Request

    from assistant.routers.documents import _form

    async def receive() -> dict[str, Any]:
        return {"type": "http.disconnect"}

    request = Request(
        {
            "type": "http",
            "method": "POST",
            "headers": [(b"content-type", Body(0).headers["content-type"].encode())],
        },
        receive,
    )
    with pytest.raises(HTTPException) as caught:
        await _form(request)
    assert caught.value.status_code == 400


async def test_uploads_wait_for_a_slot_before_their_bodies_are_read(
    api: ApiFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from assistant.routers import documents

    monkeypatch.setattr(documents, "UPLOAD_SLOTS", 1, raising=False)
    entered, release = asyncio.Event(), asyncio.Event()
    real_attach = documents.attach

    async def slow_attach(data: bytes) -> Any:
        entered.set()
        await release.wait()
        return await real_attach(data)

    monkeypatch.setattr(documents, "attach", slow_attach)
    async with api() as client:
        conversation_id = await _conversation(client)
        url = f"/conversations/{conversation_id}/documents"
        first, second = Body(0, make_pdf(["eins"])), Body(0, make_pdf(["zwei"]))
        one = asyncio.create_task(
            client.post(url, content=first, headers=first.headers)
        )
        await asyncio.wait_for(entered.wait(), 10)
        two = asyncio.create_task(
            client.post(url, content=second, headers=second.headers)
        )
        await asyncio.sleep(0.2)
        # The second upload waits for the slot without its file in memory.
        assert second.sent == 0 and not two.done()
        release.set()
        responses = await asyncio.wait_for(asyncio.gather(one, two), 30)
    assert [r.status_code for r in responses] == [201, 201]


async def test_a_conversation_holds_a_limited_number_of_files(api: ApiFactory) -> None:
    data = make_pdf(["eins"])
    async with api() as client:
        conversation_id = await _conversation(client)
        for _ in range(MAX_DOCUMENTS_PER_CONVERSATION):
            assert (await _attach(client, conversation_id, data)).status_code == 201
        response = await _attach(client, conversation_id, data)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "too_many_documents"


async def test_only_the_owner_attaches_lists_and_removes(api: ApiFactory) -> None:
    async with api() as client:
        conversation_id = await _conversation(client)
        document = (await _attach(client, conversation_id, make_pdf(["eins"]))).json()
    async with api(user=OTHER) as other:
        assert (
            await _attach(other, conversation_id, make_pdf(["x"]))
        ).status_code == 404
        assert (
            await other.get(f"/conversations/{conversation_id}/documents")
        ).status_code == 404
        removed = await other.delete(
            f"/conversations/{conversation_id}/documents/{document['id']}"
        )
        assert removed.status_code == 404
    async with api() as client:
        removed = await client.delete(
            f"/conversations/{conversation_id}/documents/{document['id']}"
        )
        assert removed.status_code == 204
        assert (
            await client.get(f"/conversations/{conversation_id}/documents")
        ).json() == []


async def test_deleting_the_conversation_deletes_its_files(
    api: ApiFactory, repo: Repository
) -> None:
    async with api() as client:
        conversation_id = await _conversation(client)
        await _attach(client, conversation_id, make_pdf(["eins"]))
        assert (
            await client.delete(f"/conversations/{conversation_id}")
        ).status_code == 204
    assert await repo.list_documents(UUID(conversation_id)) == []


async def test_unused_files_are_swept(api: ApiFactory, repo: Repository) -> None:
    from datetime import timedelta

    async with api() as client:
        conversation_id = await _conversation(client)
        await _attach(client, conversation_id, make_pdf(["eins"]))
    await repo.db.pool.execute(
        f"UPDATE {repo.db.t('document')} SET last_used_at = now() - interval '31 days'"
    )
    assert await repo.delete_unused_documents(timedelta(days=30)) == 1
    assert await repo.list_documents(UUID(conversation_id)) == []


async def test_a_run_names_its_files_in_the_note_and_shows_them_on_the_message(
    api: ApiFactory, repo: Repository
) -> None:
    async with api() as client:
        conversation_id = await _conversation(client)
        document = (
            await _attach(client, conversation_id, make_pdf([PLAN_TEXT]))
        ).json()
        response = await client.post(
            f"/conversations/{conversation_id}/runs",
            json={
                "message": {
                    "text": "Ist Einzelhandel zulässig?",
                    "documents": [document["id"]],
                }
            },
        )
        assert response.status_code == 200, response.text
        conversation = (await client.get(f"/conversations/{conversation_id}")).json()
    user = conversation["messages"][0]
    assert {
        "type": "data-documents",
        "data": [
            {
                "id": document["id"],
                "name": "plan.pdf",
                "pages": 1,
                "media_type": "application/pdf",
            }
        ],
    } in user["parts"]
    history = await repo.history(UUID(conversation_id))
    prompt = str(history)
    assert "document_read" in prompt and document["id"] in prompt
    assert "Attached with this message: plan.pdf." in prompt


async def test_a_run_naming_a_file_of_another_conversation_is_refused(
    api: ApiFactory,
) -> None:
    async with api() as client:
        first = await _conversation(client)
        document = (await _attach(client, first, make_pdf(["eins"]))).json()
        second = await _conversation(client)
        response = await client.post(
            f"/conversations/{second}/runs",
            json={"message": {"text": "Lies das", "documents": [document["id"]]}},
        )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "unknown_document"


def test_page_numbers() -> None:
    assert page_numbers("3", 10) == [3]
    assert page_numbers("10-12, 2; 3 3", 20) == [10, 11, 12, 2, 3]
    assert page_numbers("8-6", 10) == [6, 7, 8]
    assert page_numbers("9-14", 10) == [9, 10]
    with pytest.raises(InputInvalid):
        page_numbers("11", 10)
    with pytest.raises(InputInvalid):
        page_numbers("drei", 10)


def test_a_range_past_the_last_page_is_cut_to_the_documents_pages() -> None:
    import tracemalloc

    tracemalloc.start()
    try:
        assert page_numbers("1-1000000", 5) == [1, 2, 3, 4, 5]
        assert page_numbers("4-1000000, 2", 5) == [4, 5, 2]
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    # The range is cut before it is expanded: no list of a million numbers.
    assert peak < 100_000
    with pytest.raises(InputInvalid, match="pages 1 to 5"):
        page_numbers("6-1000000", 5)


async def _env_with(repo: Repository, pages: list[str | None]) -> tuple[Any, str]:
    conversation = await repo.create_conversation(USER, "catalog", None, None)
    data = make_pdf(pages)
    from assistant.documents.attach import read_document

    stored = await read_document(data)
    row = await repo.insert_document(
        conversation["id"], USER, "BEZK.pdf", "application/pdf", data, "x", stored
    )
    env = tool_env(fake_clients())
    env.repo = repo
    env.conversation_id = conversation["id"]
    env.documents = await repo.list_documents(conversation["id"])
    return env, str(row["id"])


async def test_document_read_outline_search_and_pages(repo: Repository) -> None:
    pages = [f"Kapitel {n}\nText der Seite {n}." for n in range(1, 13)]
    pages[6] = (
        "Steuerungsleitsätze\nLeitsatz II: Einzelhandel mit zentrenrelevantem Hauptsortiment nur in ZVB."
    )
    env, document = await _env_with(repo, [*pages, None])
    outline = await execute(DOCUMENT_READ, env, {"document": document})
    assert outline["outline"][6] == "p. 7: Steuerungsleitsätze"
    assert outline["outline"][12] == "p. 13: (scanned page, not read yet)"
    assert outline["scanned_pages"] == [13]
    found = await execute(
        DOCUMENT_READ, env, {"document": document, "query": "Einzelhandel ZVB"}
    )
    assert [h["page"] for h in found["hits"]] == [7]
    read = await execute(DOCUMENT_READ, env, {"document": document, "pages": "1-12"})
    assert [p["page"] for p in read["pages"]] == list(range(1, 11))
    assert "At most 10 pages" in read["note"]
    nothing = await execute(
        DOCUMENT_READ, env, {"document": document, "query": "Tiefgarage"}
    )
    assert nothing["hits"] == [] and "No page holds" in nothing["note"]


async def test_an_image_is_stored_normalized_and_read_when_an_answer_opens_it(
    api: ApiFactory, repo: Repository
) -> None:
    upload = _image("PNG")
    async with api() as client:
        conversation_id = await _conversation(client)
        response = await _attach(
            client, conversation_id, upload, "Foto Baustelle.png", "image/png"
        )
        assert response.status_code == 201, response.text
        document = response.json()
    # Stored as the normalized JPEG, never the upload: one page, not read yet.
    assert (document["name"], document["media_type"]) == (
        "Foto Baustelle.png",
        "image/jpeg",
    )
    assert (document["page_count"], document["scanned_pages"]) == (1, 1)
    stored = await repo.document_data(UUID(conversation_id), UUID(document["id"]))
    assert stored is not None and stored.startswith(b"\xff\xd8\xff")
    assert document["size_bytes"] == len(stored) != len(upload)

    env = tool_env(fake_clients())
    env.repo = repo
    env.conversation_id = UUID(conversation_id)
    env.documents = await repo.list_documents(UUID(conversation_id))
    outline = await execute(DOCUMENT_READ, env, {"document": document["id"]})
    assert outline["outline"] == ["p. 1: (image, not read yet)"]
    assert outline["scanned_pages"] == [1]
    # The model reads the stored JPEG as it is, once.
    reader = Reader()
    env.read_scans = reader
    read = await execute(DOCUMENT_READ, env, {"document": document["id"], "pages": "1"})
    assert reader.calls == [[(0, stored)]]
    assert read["pages"] == [{"page": 1, "text": "Gelesen 0", "ocr": True}]
    again = await execute(DOCUMENT_READ, env, {"document": document["id"]})
    assert again["outline"] == ["p. 1: Gelesen 0"] and len(reader.calls) == 1
    listed = await repo.list_documents(UUID(conversation_id))
    assert (listed[0]["scanned_pages"], listed[0]["ocr_pages"]) == (0, 1)


async def test_the_type_is_told_by_the_file_not_by_its_name(api: ApiFactory) -> None:
    async with api() as client:
        conversation_id = await _conversation(client)
        # A JPEG called a PDF is an image; a PDF called an image is a PDF.
        photo = await _attach(client, conversation_id, _image("JPEG"), "scan.pdf")
        plan = await _attach(
            client, conversation_id, make_pdf(["eins"]), "plan.png", "image/png"
        )
    assert photo.json()["media_type"] == "image/jpeg"
    assert plan.json()["media_type"] == "application/pdf"


async def test_document_read_caps_the_characters_of_a_read(
    repo: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    from assistant.tools import documents

    monkeypatch.setattr(documents, "MAX_READ_CHARS", 60)
    env, document = await _env_with(repo, ["A" * 50, "B" * 50, "C" * 50])
    read = await execute(DOCUMENT_READ, env, {"document": document, "pages": "1-3"})
    assert [p["page"] for p in read["pages"]] == [1, 2]
    assert read["pages"][1]["text"] == "B" * 10 + "…"
    assert "Cut at 60 characters from page 2" in read["note"]


async def test_a_long_page_is_read_to_its_end_by_following_the_cut_note(
    repo: Repository,
) -> None:
    import re

    # A plan sheet's page of 90,000 characters, each line numbered.
    whole = "\n".join(f"Zeile {n:05d}: Festsetzung." for n in range(3_600))[:90_000]
    assert len(whole) == 90_000 > 2 * MAX_READ_CHARS
    pages = [
        {"page": n, "text": text, "ocr": False, "unread": False, "scans": []}
        for n, text in ((1, whole), (2, "Seite zwei"))
    ]
    env, document = await _env_with(repo, ["x"])
    row = await repo.insert_document(
        env.conversation_id, USER, "Plan.pdf", "application/pdf", b"%PDF", "y", pages
    )
    document = str(row["id"])
    parts: list[str] = []
    args: dict[str, Any] = {"document": document, "pages": "1-2"}
    for _ in range(5):
        read = await execute(DOCUMENT_READ, env, args)
        assert read["pages"][0]["page"] == 1
        text = read["pages"][0]["text"]
        follow = re.search(r"pages='([\d-]+)' and offset=(\d+)", read.get("note") or "")
        if follow is None:
            parts.append(text)
            assert [p["page"] for p in read["pages"]] == [1, 2]
            break
        assert [p["page"] for p in read["pages"]] == [1]
        parts.append(text.removesuffix("…"))
        args = {**args, "pages": follow[1], "offset": int(follow[2])}
    # No overlap, no gap.
    assert "".join(parts) == whole and len(parts) == 3
    with pytest.raises(InputInvalid, match="characters"):
        await execute(
            DOCUMENT_READ, env, {"document": document, "pages": "2", "offset": 100}
        )


async def test_document_read_refuses_a_document_of_another_conversation(
    repo: Repository,
) -> None:
    env, _ = await _env_with(repo, ["eins"])
    _, foreign = await _env_with(repo, ["zwei"])
    with pytest.raises(InputInvalid, match="No such document in this conversation"):
        await execute(DOCUMENT_READ, env, {"document": foreign})
    with pytest.raises(InputInvalid, match="id the note lists"):
        await execute(DOCUMENT_READ, env, {"document": "BEZK.pdf"})


async def test_a_run_offers_document_read_and_the_model_reads_the_page(
    repo: Repository, settings: Any
) -> None:
    """Through the run machinery: a conversation with a file offers
    document_read, and the model reads the page that holds the words."""
    from assistant.agent import build_agent
    from assistant.bus import InMemoryEventBus
    from assistant.context import parse_context
    from assistant.events import ToolReturned
    from assistant.login import StaticLogin
    from assistant.tools.testing import ScriptedModel

    env, document = await _env_with(repo, ["Deckblatt", PLAN_TEXT])
    script = ScriptedModel(
        [
            ("document_read", {"document": document, "query": "Einzelhandel"}),
            ("document_read", {"document": document, "pages": "2"}),
        ]
    )
    manager = RunManager(
        repo,
        InMemoryEventBus(),
        settings,
        owner="a",
        agent_factory=lambda model: build_agent(script.model),
        tool_services=fake_clients(),
    )
    run_id, _ = await manager.start_run(
        env.conversation_id,
        USER,
        "Ist Einzelhandel im MU1a zulässig?",
        parse_context(None),
        login=StaticLogin(None),
        documents=[UUID(document)],
    )
    await manager.wait(run_id)
    tools = [tool.name for tool in script.infos[0].function_tools]
    assert "document_read" in tools
    assert "BEZK.pdf" in script.note(0) and document in script.note(0)
    returned = [
        e.output
        for _, e in await repo.list_events(run_id)
        if isinstance(e, ToolReturned)
    ]
    assert [h["page"] for h in returned[0]["hits"]] == [2]
    assert "800 m² Verkaufsfläche" in returned[1]["pages"][0]["text"]


async def test_the_sweeper_deletes_unused_files(
    api: ApiFactory, repo: Repository, settings: Any
) -> None:
    from assistant.bus import InMemoryEventBus

    async with api() as client:
        conversation_id = await _conversation(client)
        await _attach(client, conversation_id, make_pdf(["alt"]))
        await _attach(client, conversation_id, make_pdf(["neu"]))
    old = (await repo.list_documents(UUID(conversation_id)))[0]["id"]
    await repo.db.pool.execute(
        f"UPDATE {repo.db.t('document')} SET last_used_at = now() - interval '31 days' "
        "WHERE id = $1",
        old,
    )
    await RunManager(repo, InMemoryEventBus(), settings, owner="s").sweep_once()
    left = await repo.list_documents(UUID(conversation_id))
    assert len(left) == 1 and left[0]["id"] != old


async def test_an_attached_image_is_shown_to_its_owner_only(api: ApiFactory) -> None:
    """The chat shows a pasted or attached image (as stored, a JPEG); a PDF
    has no picture here, and nobody else sees it."""
    async with api() as client:
        conversation_id = await _conversation(client)
        image = (
            await _attach(
                client, conversation_id, _image(), "Bildschirmfoto.png", "image/png"
            )
        ).json()
        pdf = (await _attach(client, conversation_id, make_pdf(["eins"]))).json()
        shown = await client.get(
            f"/conversations/{conversation_id}/documents/{image['id']}/image"
        )
        assert shown.status_code == 200
        assert shown.headers["content-type"] == "image/jpeg"
        assert shown.content.startswith(b"\xff\xd8\xff")
        assert (
            await client.get(
                f"/conversations/{conversation_id}/documents/{pdf['id']}/image"
            )
        ).status_code == 404
    async with api(user=OTHER) as other:
        assert (
            await other.get(
                f"/conversations/{conversation_id}/documents/{image['id']}/image"
            )
        ).status_code == 404
