"""Reading attached PDFs: page texts, scanned pages, pages as PNG, search."""

import struct
import zlib

import pytest

from assistant.documents.errors import PdfUnreadable
from assistant.documents.pdf import (
    image_png,
    looks_like_text,
    page_count,
    png,
    read_pages,
    render_png,
)
from assistant.documents.search import search, terms

#: An image block on a page with text: what it shows ("text": white with
#: black lines, as a scanned clause; "photo": colours; "masked": the text
#: lines as the soft mask of black pixels, as some reports export a table)
#: and where, in points.
Block = tuple[str, float, float, float, float]

#: A page of make_pdf: its text, None for a scan, or its text with image blocks.
Page = str | None | tuple[str, list[Block]]

_SIDE = 120  # pixels of the text and photo images


def _image(
    width: int, height: int, colour_space: bytes, pixels: bytes, extra: bytes = b""
) -> bytes:
    return (
        b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace %s "
        b"/BitsPerComponent 8 %s/Length %d >>\nstream\n"
        % (width, height, colour_space, extra, len(pixels))
        + pixels
        + b"\nendstream"
    )


def make_pdf(pages: list[Page], invisible_text: bool = False) -> bytes:
    """A PDF with one A4 page per entry: the text in Helvetica (WinAnsi, so
    umlauts work); for None a page that is only an image, as a scan is; for
    (text, blocks) the text with image blocks drawn on it. ``invisible_text``
    draws the text in render mode 3, as OCR software lays it over a scan."""
    objects: list[bytes] = []

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    catalog = add(b"")  # filled in below
    page_tree = add(b"")
    font = add(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    )
    scan = add(_image(4, 4, b"/DeviceGray", b"\x80" * 16))
    # Every tenth row black, as lines of text are.
    text_rows = b"".join(
        (b"\x00" if y % 10 < 2 else b"\xff") * _SIDE for y in range(_SIDE)
    )
    text_image = add(_image(_SIDE, _SIDE, b"/DeviceGray", text_rows))
    photo = add(
        _image(
            _SIDE,
            _SIDE,
            b"/DeviceRGB",
            b"".join(
                bytes((x * 2 % 256, 200 - y, (x + y) % 256))
                for y in range(_SIDE)
                for x in range(_SIDE)
            ),
        )
    )
    # Opaque where the text image is black: black lines on the white page.
    mask = add(_image(_SIDE, _SIDE, b"/DeviceGray", bytes(255 - b for b in text_rows)))
    masked = add(
        _image(
            _SIDE,
            _SIDE,
            b"/DeviceRGB",
            b"\x00" * 3 * _SIDE * _SIDE,
            b"/SMask %d 0 R " % mask,
        )
    )
    names = {"text": b"/Im2", "photo": b"/Im3", "masked": b"/Im4"}
    kids = []
    for entry in pages:
        blocks: list[Block] = []
        if isinstance(entry, tuple):
            entry, blocks = entry
        if entry is None:
            content = b"q 500 0 0 700 50 70 cm /Im1 Do Q"
        else:
            lines = entry.encode("cp1252").split(b"\n")
            ops = [
                b"BT /F1 11 Tf 50 780 Td 14 TL" + (b" 3 Tr" if invisible_text else b"")
            ]
            for line in lines:
                escaped = (
                    line.replace(b"\\", b"\\\\")
                    .replace(b"(", b"\\(")
                    .replace(b")", b"\\)")
                )
                ops.append(b"(" + escaped + b") Tj T*")
            ops.append(b"ET")
            for kind, x, y, width, height in blocks:
                name = names[kind]
                ops.append(
                    b"q %g 0 0 %g %g %g cm %s Do Q" % (width, height, x, y, name)
                )
            content = b"\n".join(ops)
        stream = add(
            b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream"
        )
        kids.append(
            add(
                b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 595 842] /Contents %d 0 R "
                b"/Resources << /Font << /F1 %d 0 R >> "
                b"/XObject << /Im1 %d 0 R /Im2 %d 0 R /Im3 %d 0 R /Im4 %d 0 R >> >> >>"
                % (page_tree, stream, font, scan, text_image, photo, masked)
            )
        )
    objects[catalog - 1] = b"<< /Type /Catalog /Pages %d 0 R >>" % page_tree
    objects[page_tree - 1] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (
        b" ".join(b"%d 0 R" % k for k in kids),
        len(kids),
    )
    out = bytearray(b"%PDF-1.7\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        catalog,
        xref,
    )
    return bytes(out)


#: A plan sheet's page: its legend as text, its clauses as two scanned columns
#: (drawn right one first), a photo and a logo-sized text image, which are not.
PLAN_SHEET: Page = (
    "Planzeichnung\nLegende: MU Urbanes Gebiet, GRZ, GFZ, Baugrenze",
    [
        ("text", 320, 450, 230, 300),  # right column, top
        ("photo", 50, 600, 230, 150),
        ("text", 400, 60, 40, 40),  # 2 cm², a stamp
        ("text", 50, 150, 230, 400),  # left column
    ],
)


PLAN_TEXT = (
    "Textliche Festsetzungen\n"
    "1.2 Außerhalb des Baugebietes MU1a sind Einzelhandelsbetriebe nicht zulässig.\n"
    "Im MU1a sind Einzelhandelsbetriebe mit dem Kernsortiment Nahrungs- und\n"
    "Genußmittel nur bis maximal 800 m² Verkaufsfläche zulässig."
)


def test_page_texts_and_numbers() -> None:
    pages = read_pages(
        make_pdf([PLAN_TEXT, "Begründung\nZiel ist ein urbanes Gebiet."])
    )
    assert [p.number for p in pages] == [1, 2]
    assert "Einzelhandelsbetriebe" in pages[0].text
    assert "Genußmittel" in pages[0].text and "m²" in pages[0].text
    assert pages[0].text.count("\n") >= 3  # lines stay lines
    assert (pages[0].width_mm, pages[0].height_mm) == (210, 297)
    assert not pages[0].needs_ocr


def test_a_page_that_is_only_an_image_needs_ocr() -> None:
    pages = read_pages(make_pdf([PLAN_TEXT, None]))
    assert [p.needs_ocr for p in pages] == [False, True]
    assert pages[1].text == ""


def test_a_blank_page_needs_no_ocr() -> None:
    # Nothing to read on it: no model call for an empty page.
    assert read_pages(make_pdf([""]))[0].needs_ocr is False


def test_max_pages() -> None:
    data = make_pdf(["eins", "zwei", "drei"])
    assert page_count(data) == 3
    assert [p.text for p in read_pages(data, max_pages=2)] == ["eins", "zwei"]


def test_not_a_pdf() -> None:
    with pytest.raises(PdfUnreadable):
        read_pages(b"<html>not a pdf</html>")


def _png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", data[16:24])


def test_png_round_trip() -> None:
    # Two pixels, red and blue: decode the IDAT and check the bytes.
    data = png(2, 1, [b"\xff\x00\x00\x00\x00\xff"])
    assert _png_size(data) == (2, 1)
    idat_len = struct.unpack(">I", data[33:37])[0]
    raw = zlib.decompress(data[41 : 41 + idat_len])
    assert raw == b"\x00\xff\x00\x00\x00\x00\xff"


def test_render_page_as_png() -> None:
    data = make_pdf([PLAN_TEXT, None])
    image = render_png(data, 2, max_pixels=400)
    width, height = _png_size(image)
    assert max(width, height) == 400 and height > width  # A4 portrait
    with pytest.raises(ValueError):
        render_png(data, 3)


def test_scanned_text_on_a_page_with_text() -> None:
    pages = read_pages(make_pdf([PLAN_SHEET, PLAN_TEXT, None]))
    assert "Legende" in pages[0].text and not pages[0].needs_ocr
    # The two columns, left before right; not the photo, not the stamp.
    assert pages[0].text_images == (3, 0)
    assert pages[1].text_images == ()  # no images
    assert pages[2].needs_ocr and pages[2].text_images == ()


#: A scanned page of text: one image over the whole page.
WHOLE_PAGE: Block = ("text", 0, 0, 595, 842)


def test_a_scan_with_its_text_laid_over_it_needs_no_ocr() -> None:
    # A searchable PDF: the scan's text, read by OCR before, lies over it.
    ocr_text = "\n".join(
        f"§ {n} Die Grundflächenzahl im Gebiet MU{n} beträgt höchstens 0,6."
        for n in range(1, 31)
    )
    (page,) = read_pages(make_pdf([(ocr_text, [WHOLE_PAGE])], invisible_text=True))
    assert "Grundflächenzahl" in page.text and not page.needs_ocr
    assert page.text_images == ()


def test_a_short_line_over_a_scan_is_not_its_text() -> None:
    # A footer added to a scanned page lies over the scan but is not its text.
    footer = "Bebauungsplan Nr. 12, Satzungsbeschluss vom 04.05.2023, Seite 3 von 9"
    assert 60 <= len(footer) <= 100
    for invisible in (False, True):
        (page,) = read_pages(make_pdf([(footer, [WHOLE_PAGE])], invisible))
        assert not page.needs_ocr and page.text_images == (0,)


def test_looks_like_text() -> None:
    white = [b"\xff" * 30] * 10
    lines = [b"\x00" * 30 if y % 5 == 0 else b"\xff" * 30 for y in range(10)]
    red = [b"\xff\x00\x00" * 10] * 10
    assert looks_like_text(lines)
    assert not looks_like_text(white)  # nothing written on it
    assert not looks_like_text(red)
    assert not looks_like_text([])


def test_an_image_on_a_page_as_png() -> None:
    data = make_pdf([PLAN_SHEET])
    assert _png_size(image_png(data, 1, 3)) == (120, 120)  # as stored
    assert _png_size(image_png(data, 1, 3, max_pixels=50)) == (40, 40)
    with pytest.raises(ValueError):
        image_png(data, 1, 4)


def test_small_images_cost_no_check(monkeypatch: pytest.MonkeyPatch) -> None:
    # A report's logo on every page must not use up the checks before the
    # table on page 47: only images large enough to hold text are decoded.
    from assistant.documents import pdf

    monkeypatch.setattr(pdf, "MAX_IMAGE_CHECKS", 1)
    stamps: list[Block] = [("text", 400, 60 + 50 * n, 40, 40) for n in range(3)]
    (page,) = read_pages(
        make_pdf([(PLAN_TEXT, [*stamps, ("masked", 50, 150, 230, 400)])])
    )
    assert page.text_images == (3,)


def _png_rows(data: bytes) -> list[bytes]:
    """The RGB rows of a PNG that `png` wrote (filter 0 on every row)."""
    width, height = _png_size(data)
    idat_len = struct.unpack(">I", data[33:37])[0]
    raw = zlib.decompress(data[41 : 41 + idat_len])
    line = 1 + 3 * width
    return [raw[y * line + 1 : (y + 1) * line] for y in range(height)]


def test_text_in_an_image_mask_is_read_as_drawn() -> None:
    # A table exported as black pixels whose letters are the image's soft
    # mask: stored, a plain fill; drawn on the page, text to read.
    data = make_pdf([(PLAN_TEXT, [("masked", 50, 150, 230, 400)])])
    (page,) = read_pages(data)
    assert not page.needs_ocr and page.text_images == (0,)
    drawn = image_png(data, 1, 0)
    assert max(_png_size(drawn)) == _SIDE  # drawn at its stored size
    assert looks_like_text(_png_rows(drawn))


def test_terms() -> None:
    assert terms("Ist Einzelhandel im MU zulässig?") == ["einzelhandel", "zulässig"]


def test_search_inside_words_and_ranking() -> None:
    pages = [
        (1, "Planzeichnung, Legende, Nutzungsschablone"),
        (2, PLAN_TEXT),
        (3, "Begründung: Einzelhandel soll im Zentrum bleiben."),
    ]
    hits = search(pages, "Einzelhandel Verkaufsfläche")
    assert [h.page for h in hits] == [2, 3]  # page 2 holds both words
    assert "Einzelhandelsbetriebe" in hits[0].snippet
    assert search(pages, "Tiefgarage") == []
    assert search(pages, "und der") == []


async def test_a_transcription_reads_without_reasoning_and_with_room() -> None:
    # Reasoning off, and an output limit of its own: some providers' default is
    # spent on a reasoning model's thinking before it writes the text.
    from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
    from pydantic_ai.models.function import AgentInfo, FunctionModel

    from assistant.documents.ocr import OCR_MAX_TOKENS, transcribe

    seen: list[dict] = []

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen.append(dict(info.model_settings or {}))
        return ModelResponse(parts=[TextPart("1.2 Einzelhandel")])

    text = await transcribe(FunctionModel(answer), png(1, 1, [b"\xff\xff\xff"]))
    assert text == "1.2 Einzelhandel"
    assert [(s["max_tokens"], s["openai_reasoning_effort"]) for s in seen] == [
        (OCR_MAX_TOKENS, "none")
    ]


async def test_a_scan_goes_to_the_model_as_the_image_type_it_is() -> None:
    # A scan rendered from a PDF is a PNG, an attached image the stored JPEG.
    from pydantic_ai import BinaryContent
    from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
    from pydantic_ai.models.function import AgentInfo, FunctionModel

    from assistant.documents.ocr import transcribe

    seen: list[str] = []

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        for part in messages[-1].parts:
            content = getattr(part, "content", None)
            if isinstance(content, list):
                seen.extend(
                    c.media_type for c in content if isinstance(c, BinaryContent)
                )
        return ModelResponse(parts=[TextPart("Ein Foto")])

    await transcribe(FunctionModel(answer), png(1, 1, [b"\xff\xff\xff"]))
    await transcribe(FunctionModel(answer), b"\xff\xd8\xff\xe0 a stored photo")
    assert seen == ["image/png", "image/jpeg"]


@pytest.mark.parametrize("status", [400, 500])
async def test_a_refused_reasoning_setting_reads_again_with_the_defaults(
    status: int,
) -> None:
    from pydantic_ai.exceptions import ModelHTTPError
    from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
    from pydantic_ai.models.function import AgentInfo, FunctionModel
    from pydantic_ai.usage import RunUsage

    from assistant.documents.ocr import OCR_MAX_TOKENS, transcribe

    seen: list[dict] = []

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        settings = dict(info.model_settings or {})
        seen.append(settings)
        if "openai_reasoning_effort" in settings:
            raise ModelHTTPError(status, "model", {"error": "reasoning_effort"})
        return ModelResponse(parts=[TextPart("1.2 Einzelhandel")])

    usage = RunUsage()
    if status != 400:
        # Anything but the refusal of the setting is the caller's to handle.
        with pytest.raises(ModelHTTPError):
            await transcribe(FunctionModel(answer), png(1, 1, [b"\xff"]), usage=usage)
        assert len(seen) == 1
        return
    text = await transcribe(FunctionModel(answer), png(1, 1, [b"\xff"]), usage=usage)
    assert text == "1.2 Einzelhandel"
    assert seen[1] == {"max_tokens": OCR_MAX_TOKENS}
    assert usage.requests >= 1
