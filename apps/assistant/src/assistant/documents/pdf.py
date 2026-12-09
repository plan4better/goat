"""Reading a PDF for the assistant: the text of each page, what of it is only
in images (scans, which need OCR), and a page or such an image as a PNG.

Text can hide in images two ways. A scanned page holds one image and no text.
A plan sheet holds text, the drawing's labels, and may hold its textual
clauses pasted in as scans of a few text columns: those images are found by
their size and their look, mostly white with dark text and little colour,
which tells them from a logo, a photo or a map. Such an image whose text the
page already holds is not listed: a searchable PDF lays the text OCR read
over each scan (usually invisible), so the text lying within the image's
bounds, as much of it as a page of text has, is the image's text. A short
line over a scan (a footer or a stamp added later) is not. Some reports export
a table as an image of one colour whose letters are its soft mask (their
opacity): its stored pixels are a plain fill, so such an image is judged and
read as drawn on the page, the only way its text shows.

PDFium reads it, through pypdfium2 (the PDF engine of Chrome; Apache-2.0 and
BSD): pypdf, which goatlib has, gives up on the plan sheets of a Bebauungsplan,
whose CAD drawings exceed its token limit per content stream, and is slow on a
300-page planning report; PyMuPDF is AGPL. PDFium hands over raw pixels, which
`png` packs with zlib, so rendering a page needs no imaging library either.

Nothing here runs in the service: a PDF is a file anyone can upload, read by
a large C library, so it is read in the sandboxed child process
(`documents.sandbox`), one file per process. PDFium is not thread-safe, which
does not matter there: the child has a single thread.
"""

import struct
import zlib
from collections.abc import Sequence
from dataclasses import dataclass

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from assistant.documents.errors import PdfUnreadable

#: A page with fewer characters than this that holds an image is a scan: its
#: text is in the image, for OCR. A page of a plan sheet has thousands.
SCAN_MAX_CHARS = 40
#: The longest side of a rendered page, in pixels: enough for a model to read
#: the text of an A4 scan, and well inside what vision models accept.
RENDER_MAX_PIXELS = 2000
_MM_PER_POINT = 25.4 / 72
#: An image on a page with text is read as scanned text when it is at least
#: this large on the page (a logo or a stamp is not) and in pixels (a strip of
#: two lines at 300 dpi is 200 high) ...
TEXT_IMAGE_MIN_CM2 = 20
TEXT_IMAGE_MIN_PIXELS = 100
#: ... and its pixels look like text: this share light, this share dark (the
#: letters), at most this share coloured. Columns of a scanned clause measure
#: 0.88 to 0.91 light, 0.08 to 0.16 dark and under 0.03 coloured.
TEXT_IMAGE_MIN_LIGHT = 0.6
TEXT_IMAGE_MIN_DARK = 0.01
TEXT_IMAGE_MAX_COLOUR = 0.1
#: An image of scanned text is the page's own text, read before, when the
#: page's text within its bounds holds at least this many characters (not
#: counting spaces) per cm² of the image: a page of text has several, a
#: footer over a whole-page scan a fraction of one.
TEXT_OVER_IMAGE_MIN_PER_CM2 = 0.5
#: Images of a file checked that way, each decoded for it (0.1 s for a
#: 2000 x 3000 scan): a report full of photos is not decoded whole.
MAX_IMAGE_CHECKS = 200
#: Stored pixels whose brightness spans at most this are one tone, a plain
#: fill: what the image shows lies in its mask, and only drawn does it show.
_ONE_TONE_SPAN = 16
#: The longest side, in pixels, an image of one tone is drawn at to judge it:
#: enough for the share of light and dark of a table's letters and lines.
_DRAWN_CHECK_PIXELS = 400
#: Images side by side by more than this are in different columns, read left
#: to right, each top down.
_COLUMN_MM = 20
_CHANNELS = {"L": 1, "BGR": 3, "BGRA": 4, "BGRX": 4}


@dataclass(frozen=True)
class PdfPage:
    #: 1-based, as people and citations count pages.
    number: int
    text: str
    width_mm: int
    height_mm: int
    #: No text worth the name but an image: a scanned page.
    needs_ocr: bool
    #: On a page with text, its images that look like scanned text, by their
    #: position among the page's images, in reading order (`image_png`).
    text_images: tuple[int, ...] = ()


def _open(data: bytes) -> pdfium.PdfDocument:
    try:
        return pdfium.PdfDocument(data)
    except pdfium.PdfiumError as e:
        raise PdfUnreadable(f"The file cannot be read as a PDF: {e}") from e


def _images(page: pdfium.PdfPage) -> list[pdfium.PdfImage]:
    return list(page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE]))


def _rgb_rows(bitmap: pdfium.PdfBitmap, step: int = 1) -> list[bytes]:
    """The bitmap's rows as RGB, every `step`th pixel of every `step`th row."""
    channels = _CHANNELS[bitmap.mode]
    buffer = bytes(bitmap.buffer)
    rows = []
    for y in range(0, bitmap.height, step):
        line = buffer[y * bitmap.stride : y * bitmap.stride + bitmap.width * channels]
        stride = channels * step
        if channels == 1:
            red = green = blue = line[::step]
        else:  # BGR in memory
            blue, green, red = line[0::stride], line[1::stride], line[2::stride]
        row = bytearray(3 * len(red))
        row[0::3], row[1::3], row[2::3] = red, green, blue
        rows.append(bytes(row))
    return rows


def looks_like_text(rows: list[bytes]) -> bool:
    """Whether RGB rows look like scanned text: mostly light, some dark, little colour."""
    light = dark = colour = total = 0
    for row in rows:
        for x in range(0, len(row), 3):
            red, green, blue = row[x], row[x + 1], row[x + 2]
            luminance = (299 * red + 587 * green + 114 * blue) // 1000
            light += luminance > 200
            dark += luminance < 110
            colour += max(red, green, blue) - min(red, green, blue) > 40
            total += 1
    return bool(total) and (
        light >= TEXT_IMAGE_MIN_LIGHT * total
        and dark >= TEXT_IMAGE_MIN_DARK * total
        and colour <= TEXT_IMAGE_MAX_COLOUR * total
    )


def _one_tone(rows: list[bytes]) -> bool:
    """Whether RGB rows are all about one brightness: a plain fill."""
    lowest, highest = 255, 0
    for row in rows:
        for x in range(0, len(row), 3):
            luminance = (299 * row[x] + 587 * row[x + 1] + 114 * row[x + 2]) // 1000
            lowest, highest = min(lowest, luminance), max(highest, luminance)
            if highest - lowest > _ONE_TONE_SPAN:
                return False
    return bool(rows)


def _render(
    page: pdfium.PdfPage,
    scale: float,
    crop: tuple[float, float, float, float] = (0, 0, 0, 0),
) -> list[bytes]:
    """The page drawn at `scale`, less `crop` (points cut off left, bottom,
    right, top), as RGB rows."""
    # Three bytes a pixel, in RGB order as PNG stores them: PDFium's BGR with
    # the byte order reversed.
    bitmap = page.render(
        scale=scale,
        crop=crop,
        force_bitmap_format=pdfium_c.FPDFBitmap_BGR,
        rev_byteorder=True,
    )
    try:
        buffer = bytes(bitmap.buffer)
        w, h, stride = bitmap.width, bitmap.height, bitmap.stride
        return [buffer[y * stride : y * stride + w * 3] for y in range(h)]
    finally:
        bitmap.close()


def _drawn(
    page: pdfium.PdfPage, image: pdfium.PdfImage, max_pixels: int
) -> list[bytes]:
    """The image as drawn on the page, mask and all, on the page's white: RGB
    rows whose longest side is `max_pixels`. A rotated page is drawn turned,
    so its image positions do not crop it: PdfiumError, as for an image
    that cannot be drawn."""
    if page.get_rotation() % 360:
        raise pdfium.PdfiumError("A rotated page's image is not drawn alone.")
    left, bottom, right, top = image.get_pos()
    width, height = page.get_size()
    crop = (
        max(0.0, left),
        max(0.0, bottom),
        max(0.0, width - right),
        max(0.0, height - top),
    )
    return _render(page, max_pixels / max(right - left, top - bottom, 1.0), crop)


def _large_enough(image: pdfium.PdfImage) -> bool:
    """Whether the image is large enough on the page to hold scanned text."""
    left, bottom, right, top = image.get_pos()
    area = (right - left) * (top - bottom) * _MM_PER_POINT**2 / 100
    return bool(area >= TEXT_IMAGE_MIN_CM2)


def _is_text_image(page: pdfium.PdfPage, image: pdfium.PdfImage) -> bool:
    """Whether a large enough image's pixels look like scanned text."""
    try:
        bitmap = image.get_bitmap(render=False)
    except pdfium.PdfiumError:
        return False
    try:
        if bitmap.mode not in _CHANNELS or min(bitmap.width, bitmap.height) < (
            TEXT_IMAGE_MIN_PIXELS
        ):
            return False
        # About 40,000 pixels are enough to tell.
        step = max(1, int((bitmap.width * bitmap.height / 40_000) ** 0.5))
        rows = _rgb_rows(bitmap, step)
    finally:
        bitmap.close()
    if looks_like_text(rows):
        return True
    try:
        return _one_tone(rows) and looks_like_text(
            _drawn(page, image, _DRAWN_CHECK_PIXELS)
        )
    except pdfium.PdfiumError:
        return False


def _text_over(textpage: pdfium.PdfTextPage, image: pdfium.PdfImage) -> bool:
    """Whether the page's text within the image's bounds is the image's text
    (``TEXT_OVER_IMAGE_MIN_PER_CM2``), as on a scan with its OCR text laid over."""
    left, bottom, right, top = image.get_pos()
    area_cm2: float = (right - left) * (top - bottom) * _MM_PER_POINT**2 / 100
    over: str = textpage.get_text_bounded(left, bottom, right, top)
    return len("".join(over.split())) >= TEXT_OVER_IMAGE_MIN_PER_CM2 * area_cm2


def _reading_order(images: list[tuple[int, pdfium.PdfImage]]) -> tuple[int, ...]:
    def key(item: tuple[int, pdfium.PdfImage]) -> tuple[int, float]:
        left, _, _, top = item[1].get_pos()
        return round(left * _MM_PER_POINT / _COLUMN_MM), -top

    return tuple(index for index, _ in sorted(images, key=key))


def _text(page: pdfium.PdfPage) -> str:
    textpage = page.get_textpage()
    try:
        # PDFium ends lines with CRLF.
        text: str = textpage.get_text_bounded()
        return text.replace("\r\n", "\n").strip()
    finally:
        textpage.close()


def page_count(data: bytes) -> int:
    pdf = _open(data)
    try:
        return len(pdf)
    finally:
        pdf.close()


def read_pages(data: bytes, max_pages: int | None = None) -> list[PdfPage]:
    """Every page's text, up to `max_pages` pages, and what of it needs OCR."""
    pdf = _open(data)
    try:
        pages = []
        checks = MAX_IMAGE_CHECKS
        for index in range(min(len(pdf), max_pages or len(pdf))):
            page = pdf[index]
            try:
                text = _text(page)
                width, height = page.get_size()
                images = _images(page)
                scan = bool(images) and len("".join(text.split())) < SCAN_MAX_CHARS
                text_images: list[tuple[int, pdfium.PdfImage]] = []
                if not scan:
                    textpage: pdfium.PdfTextPage | None = None
                    try:
                        for position, image in enumerate(images):
                            # A logo or a stamp costs no check: only images
                            # large enough are decoded.
                            if not _large_enough(image):
                                continue
                            if checks <= 0:
                                break
                            checks -= 1
                            if not _is_text_image(page, image):
                                continue
                            if textpage is None:
                                textpage = page.get_textpage()
                            if not _text_over(textpage, image):
                                text_images.append((position, image))
                    finally:
                        if textpage is not None:
                            textpage.close()
                pages.append(
                    PdfPage(
                        number=index + 1,
                        text=text,
                        width_mm=round(width * _MM_PER_POINT),
                        height_mm=round(height * _MM_PER_POINT),
                        needs_ocr=scan,
                        text_images=_reading_order(text_images),
                    )
                )
            finally:
                page.close()
        return pages
    finally:
        pdf.close()


def png(width: int, height: int, rows: list[bytes]) -> bytes:
    """An 8-bit RGB PNG from its rows of pixels."""

    def chunk(kind: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body))
            + kind
            + body
            + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
        )

    raw = b"".join(b"\x00" + row for row in rows)
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )


def _render_page(
    pdf: pdfium.PdfDocument, number: int, max_pixels: int = RENDER_MAX_PIXELS
) -> bytes:
    if not 1 <= number <= len(pdf):
        raise ValueError(f"The PDF has no page {number}; it has {len(pdf)}.")
    page = pdf[number - 1]
    try:
        width, height = page.get_size()
        rows = _render(page, max_pixels / max(width, height))
        return png(len(rows[0]) // 3, len(rows), rows)
    finally:
        page.close()


def _page_image(
    pdf: pdfium.PdfDocument,
    number: int,
    position: int,
    max_pixels: int = RENDER_MAX_PIXELS,
) -> bytes:
    if not 1 <= number <= len(pdf):
        raise ValueError(f"The PDF has no page {number}; it has {len(pdf)}.")
    page = pdf[number - 1]
    try:
        images = _images(page)
        if not 0 <= position < len(images):
            raise ValueError(f"Page {number} has no image {position}.")
        image = images[position]
        bitmap = image.get_bitmap(render=False)
        try:
            longest = max(bitmap.width, bitmap.height)
            rows = _rgb_rows(bitmap, -(-longest // max_pixels))
        finally:
            bitmap.close()
        if _one_tone(rows):
            # What it shows lies in its mask: drawn, at its stored size.
            try:
                rows = _drawn(page, image, min(longest, max_pixels))
            except pdfium.PdfiumError:
                pass
        return png(len(rows[0]) // 3, len(rows), rows)
    finally:
        page.close()


def render_png(data: bytes, number: int, max_pixels: int = RENDER_MAX_PIXELS) -> bytes:
    """Page `number` (1-based) as a PNG whose longest side is `max_pixels`."""
    pdf = _open(data)
    try:
        return _render_page(pdf, number, max_pixels)
    finally:
        pdf.close()


def image_png(
    data: bytes, number: int, position: int, max_pixels: int = RENDER_MAX_PIXELS
) -> bytes:
    """Image `position` of page `number` (as `PdfPage.text_images` counts
    them) as a PNG, its pixels as stored, every n-th one so that the longest
    side is at most `max_pixels`; an image of one tone as drawn on the page,
    since its mask holds what it shows."""
    pdf = _open(data)
    try:
        return _page_image(pdf, number, position, max_pixels)
    finally:
        pdf.close()


def scan_pngs(
    data: bytes, scans: Sequence[tuple[int, int | None]]
) -> list[bytes | None]:
    """Each scan, (page number, image position or None for the whole page),
    as a PNG, the file opened once for all; None for one PDFium cannot
    render, which stays unread rather than failing the others."""
    pdf = _open(data)
    try:
        out: list[bytes | None] = []
        for number, position in scans:
            try:
                out.append(
                    _render_page(pdf, number)
                    if position is None
                    else _page_image(pdf, number, position)
                )
            except (pdfium.PdfiumError, ValueError, MemoryError):
                out.append(None)
        return out
    finally:
        pdf.close()
