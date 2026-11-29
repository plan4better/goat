"""The sandbox attached files are read in: what a locked-down child can no
longer do, how the service treats its answers, and how an image is
normalized there."""

import io
import json
import struct
import subprocess
import sys
import textwrap
import time
import zlib
from pathlib import Path
from typing import Any

import pytest
from PIL import ExifTags, Image, ImageCms

from assistant.documents import images, sandbox
from assistant.documents.attach import sniff
from assistant.documents.errors import ImageTooLarge, ImageUnreadable, PdfUnreadable
from assistant.documents.sandbox import SandboxFailed
from tests.test_documents_pdf import PLAN_TEXT, make_pdf

JPEG = b"\xff\xd8\xff"

# -- what the locked-down child can no longer do --------------------------------

#: Runs in a child of its own: locks itself in as the worker does, then tries
#: what a taken-over reader would. Signals are tried with signal 0, which
#: sends nothing, so a sandbox that failed does not end the test run.
_PROBE = textwrap.dedent(
    """
    import ctypes, json, os, platform, socket, sys, threading

    from assistant.documents import sandbox_worker

    secret, scratch = sys.argv[1], sys.argv[2]
    parent = os.getppid()
    libc = ctypes.CDLL(None, use_errno=True)
    numbers = sandbox_worker._DENIED.get(platform.machine(), {})
    enforced = sandbox_worker.lock_down(512, 30)


    def attempt(action):
        try:
            action()
        except BaseException as exc:
            return type(exc).__name__
        return "allowed"


    def read(path):
        with open(path, "rb") as file:
            file.read(1)


    def write(path):
        with open(path, "w") as file:
            file.write("x")


    def call(name, *args):
        # A system call by its number, past what Python and libc offer.
        def run():
            ctypes.set_errno(0)
            if libc.syscall(numbers[name], *args) == -1:
                raise OSError(ctypes.get_errno(), name)
        return run


    def thread():
        threading.Thread(target=lambda: None).start()


    files = {
        "a file of the service": attempt(lambda: read(secret)),
        "/etc/passwd": attempt(lambda: read("/etc/passwd")),
        "its own environment": attempt(lambda: read("/proc/self/environ")),
        "the service's environment": attempt(lambda: read(f"/proc/{parent}/environ")),
        "the service's memory": attempt(lambda: read(f"/proc/{parent}/mem")),
        "listing a folder": attempt(lambda: os.listdir(scratch)),
        "writing a file": attempt(lambda: write(os.path.join(scratch, "out"))),
        "writing to /tmp": attempt(lambda: write("/tmp/goat-sandbox-probe")),
    }
    calls = {
        "a TCP socket": attempt(lambda: socket.socket(socket.AF_INET, socket.SOCK_STREAM)),
        "a UDP socket": attempt(lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM)),
        "a unix socket": attempt(lambda: socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)),
        "a socket pair": attempt(socket.socketpair),
        "fork": attempt(os.fork),
        "a thread": attempt(thread),
        "exec": attempt(lambda: os.execv("/bin/true", ["true"])),
        "kill": attempt(lambda: os.kill(parent, 0)),
        "rt_sigqueueinfo": attempt(call("rt_sigqueueinfo", parent, 0, None)),
        "pidfd_open": attempt(call("pidfd_open", parent, 0)),
        "ptrace": attempt(call("ptrace", 16, parent, 0, 0)),
    }
    still = {
        # A module of the standard library not loaded yet: an import on use.
        "a late import": attempt(lambda: __import__("colorsys")),
        "its own code": attempt(lambda: read(sandbox_worker.__file__)),
    }
    print(json.dumps({"enforced": enforced, "files": files, "calls": calls, "still": still}))
    """
)


@pytest.fixture(scope="module")
def probe(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    folder = tmp_path_factory.mktemp("service")
    secret = folder / "secrets.env"
    secret.write_text("POSTGRES_PASSWORD=geheim")
    done = subprocess.run(
        [sys.executable, "-I", "-B", "-c", _PROBE, str(secret), str(folder)],
        capture_output=True,
        text=True,
        env=sandbox.ENVIRONMENT,
        cwd="/",
        timeout=60,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    result: dict[str, Any] = json.loads(done.stdout)
    result["folder"] = folder
    return result


def test_a_locked_down_child_reads_and_writes_no_file_of_the_service(
    probe: dict[str, Any],
) -> None:
    if probe["enforced"]["landlock"] < 1:
        pytest.skip("This kernel has no Landlock.")
    assert set(probe["files"].values()) == {"PermissionError"}, probe["files"]
    assert not (probe["folder"] / "out").exists()
    assert not Path("/tmp/goat-sandbox-probe").exists()
    # What it still needs: its own code, and imports that happen on use.
    assert set(probe["still"].values()) == {"allowed"}, probe["still"]


def test_a_locked_down_child_opens_no_socket_starts_nothing_and_signals_nobody(
    probe: dict[str, Any],
) -> None:
    if not probe["enforced"]["seccomp"]:
        pytest.skip("No seccomp filter for this architecture.")
    calls = dict(probe["calls"])
    # Python reports a thread that cannot start as a RuntimeError.
    assert calls.pop("a thread") in ("RuntimeError", "PermissionError")
    assert set(calls.values()) == {"PermissionError"}, calls


async def test_the_child_gets_nothing_of_the_services_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "geheim")
    monkeypatch.setenv("PYTHONPATH", "/somewhere")
    monkeypatch.setattr(
        sandbox,
        "WORKER",
        (
            "-I",
            "-c",
            "import json, os; print(json.dumps({'ok': True, 'result': "
            "{'env': dict(os.environ), 'cwd': os.getcwd()}}))",
        ),
    )
    result = await sandbox.run("read_pages", {}, b"x" * 1_000_000)
    assert result == {"env": sandbox.ENVIRONMENT, "cwd": "/"}


# -- the service and the child's answers -----------------------------------------


def _answers(monkeypatch: pytest.MonkeyPatch, answer: Any, code: int = 0) -> None:
    """A child that answers ``answer`` (text as it is, anything else as JSON)
    whatever it is asked, and reads none of the file."""
    text = answer if isinstance(answer, str) else json.dumps(answer)
    script = f"import sys; sys.stdout.write({text!r}); sys.exit({code})"
    monkeypatch.setattr(sandbox, "WORKER", ("-c", script))


@pytest.mark.parametrize(
    "answer",
    [
        "",
        "not JSON",
        "[1, 2]",
        '"text"',
        {"ok": True, "result": 5},
        {"ok": True, "result": [{"number": 1}]},
        # Pages are numbered 1, 2, 3: by these they are stored and read.
        {"ok": True, "result": [{"number": 2, "text": "", "needs_ocr": False, "text_images": []}]},
        {"ok": True, "result": [{"number": 1, "text": "", "needs_ocr": False, "text_images": [-1]}]},
        {"ok": False, "error": "memory", "message": "out of memory"},
        {"ok": False, "error": "lockdown", "message": "seccomp filter refused"},
    ],
)  # fmt: skip
async def test_an_answer_that_makes_no_sense_is_refused(
    monkeypatch: pytest.MonkeyPatch, answer: Any
) -> None:
    _answers(monkeypatch, answer)
    with pytest.raises(SandboxFailed):
        await sandbox.read_pages(b"%PDF-1.7", 10)


async def test_a_crashed_child_is_a_failed_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _answers(monkeypatch, '{"ok": tr', code=-11)
    with pytest.raises(SandboxFailed, match="could not be read"):
        await sandbox.read_pages(b"%PDF-1.7", 10)


async def test_what_the_child_could_not_read_is_named_by_the_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _answers(monkeypatch, {"ok": False, "error": "unreadable", "message": "kaputt"})
    with pytest.raises(PdfUnreadable, match="kaputt"):
        await sandbox.read_pages(b"%PDF-1.7", 10)
    with pytest.raises(ImageUnreadable, match="kaputt"):
        await sandbox.normalize_image(b"\x89PNG")
    _answers(monkeypatch, {"ok": False, "error": "too_large", "message": "zu gross"})
    with pytest.raises(ImageTooLarge, match="zu gross"):
        await sandbox.normalize_image(b"\x89PNG")


async def test_page_text_is_cleaned_of_what_the_database_refuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = {"number": 1, "text": "MU\x001a \ud800Ende", "needs_ocr": False, "text_images": [2]}  # fmt: skip
    _answers(monkeypatch, {"ok": True, "result": [page]})
    pages = await sandbox.read_pages(b"%PDF-1.7", 10)
    assert [(p.number, p.text, p.text_images) for p in pages] == [
        (1, "MU1a Ende", (2,))
    ]


async def test_only_images_go_on_from_the_child(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import base64

    def b64(data: bytes) -> str:
        return base64.b64encode(data).decode()

    png = b"\x89PNG\r\n\x1a\n" + b"pixels"
    _answers(monkeypatch, {"ok": True, "result": [b64(png), b64(b"<html>"), None]})
    scans: list[tuple[int, int | None]] = [(1, None), (2, None), (3, 0)]
    assert await sandbox.scan_pngs(b"%PDF", scans) == [png, None, None]
    # One answer per scan asked for, each base64.
    with pytest.raises(SandboxFailed):
        await sandbox.scan_pngs(b"%PDF", scans[:2])
    _answers(monkeypatch, {"ok": True, "result": ["not base64!", None, None]})
    with pytest.raises(SandboxFailed):
        await sandbox.scan_pngs(b"%PDF", scans)
    for data in (b"<svg/>", JPEG + b"x" * (sandbox.MAX_NORMALIZED_BYTES + 1)):
        _answers(
            monkeypatch,
            {"ok": True, "result": {"data": b64(data), "width": 1, "height": 1}},
        )
        with pytest.raises(SandboxFailed):
            await sandbox.normalize_image(b"\x89PNG")


async def test_a_child_that_takes_too_long_is_killed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sandbox, "TIMEOUT_SECONDS", 0.3)
    monkeypatch.setattr(sandbox, "WORKER", ("-c", "import time; time.sleep(60)"))
    started = time.monotonic()
    with pytest.raises(SandboxFailed, match="took over"):
        await sandbox.read_pages(b"%PDF-1.7", 10)
    assert time.monotonic() - started < 10


async def test_a_child_that_writes_too_much_is_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # It would write for a minute: it is killed once it wrote more than allowed.
    monkeypatch.setattr(sandbox, "MAX_OUTPUT", 100_000)
    monkeypatch.setattr(
        sandbox,
        "WORKER",
        ("-c", "import sys, time\nwhile True: sys.stdout.write('x' * 65536)"),
    )
    started = time.monotonic()
    with pytest.raises(SandboxFailed, match="too much"):
        await sandbox.read_pages(b"%PDF-1.7", 10)
    assert time.monotonic() - started < 10


async def test_a_file_that_needs_more_memory_than_allowed_fails_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 16 MB for an image of 9 million pixels, which takes 36: the child fails
    # and says so (or is killed), the service gets a failed read.
    monkeypatch.setattr(sandbox, "MEMORY_MB", 16)
    monkeypatch.setattr(sandbox, "MIN_MEMORY_MB", 16)
    with pytest.raises(SandboxFailed):
        await sandbox.normalize_image(_png(Image.new("RGB", (3000, 3000), "navy")))


def test_a_child_gets_no_more_memory_than_the_container_has_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def left(limit: str, used_mb: int) -> int:
        (tmp_path / "memory.max").write_text(limit)
        (tmp_path / "memory.current").write_text(str(used_mb * 1024 * 1024))
        return sandbox._memory_mb()

    # Outside a container there is nothing to read: the whole budget.
    monkeypatch.setattr(sandbox, "CGROUP", tmp_path)
    assert sandbox._memory_mb() == sandbox.MEMORY_MB
    assert left("max", 300) == sandbox.MEMORY_MB
    # The chart's limit leaves room for two children at once ...
    assert left(str(2048 * 1024 * 1024), 350) == sandbox.MEMORY_MB
    # ... a tighter one is shared between them, less a reserve for the service,
    assert left(str(1024 * 1024 * 1024), 300) == (1024 - 300 - sandbox.RESERVE_MB) // 2
    # and a full container still lets a child start and say that it failed.
    assert left(str(1024 * 1024 * 1024), 1000) == sandbox.MIN_MEMORY_MB


def test_file_cache_the_kernel_can_drop_counts_as_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sandbox, "CGROUP", tmp_path)
    mb = 1024 * 1024
    (tmp_path / "memory.max").write_text(str(1024 * mb))
    # Nearly all of it in use, most of that inactive file cache (spooled
    # uploads, files read): what is in use is the rest.
    (tmp_path / "memory.current").write_text(str(1000 * mb))

    def left(stat: str | None) -> int:
        path = tmp_path / "memory.stat"
        path.unlink(missing_ok=True)
        if stat is not None:
            path.write_text(stat)
        return sandbox._memory_mb()

    stat = f"anon {200 * mb}\nfile {750 * mb}\nactive_file {50 * mb}\n"
    assert (
        left(stat + f"inactive_file {700 * mb}\nslab 0\n")
        == (1024 - 300 - sandbox.RESERVE_MB) // 2
    )
    # Without memory.stat, or with one that makes no sense, as before.
    assert left(None) == sandbox.MIN_MEMORY_MB
    assert left(stat) == sandbox.MIN_MEMORY_MB
    assert left("inactive_file lots\n") == sandbox.MIN_MEMORY_MB
    assert left(f"inactive_file {2000 * mb}\n") == sandbox.MIN_MEMORY_MB


async def test_a_pdf_is_read_in_the_child() -> None:
    pages = await sandbox.read_pages(make_pdf([PLAN_TEXT, None]), 10)
    assert [(p.number, p.needs_ocr) for p in pages] == [(1, False), (2, True)]
    assert "Einzelhandelsbetriebe" in pages[0].text
    (png,) = await sandbox.scan_pngs(make_pdf([PLAN_TEXT, None]), [(2, None)])
    assert png is not None and png.startswith(b"\x89PNG")
    with pytest.raises(PdfUnreadable):
        await sandbox.read_pages(b"%PDF-1.7\nbroken", 10)


# -- images -----------------------------------------------------------------------


def _png(image: Image.Image, **options: Any) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, "PNG", **options)
    return buffer.getvalue()


def _opened(data: bytes) -> Image.Image:
    assert data.startswith(JPEG)
    image = Image.open(io.BytesIO(data))
    image.load()
    return image


def _near(pixel: Any, colour: tuple[int, int, int], within: int = 40) -> bool:
    return all(abs(a - b) <= within for a, b in zip(pixel, colour, strict=True))


def _photo(size: tuple[int, int] = (40, 20), orientation: int = 6) -> bytes:
    """A phone's JPEG: its left half red and its right half blue as stored,
    to be shown turned (``orientation``), with the place it was taken at, the
    phone's name, a comment and a colour profile."""
    width, height = size
    image = Image.new("RGB", size, (255, 0, 0))
    image.paste((0, 0, 255), (width // 2, 0, width, height))
    exif = Image.Exif()
    exif[ExifTags.Base.Orientation] = orientation
    exif[ExifTags.Base.Make] = "GOATPhone"
    gps = exif.get_ifd(ExifTags.IFD.GPSInfo)
    gps[ExifTags.GPS.GPSLatitudeRef] = "N"
    gps[ExifTags.GPS.GPSLatitude] = (50.0, 44.0, 2.5)
    buffer = io.BytesIO()
    image.save(
        buffer,
        "JPEG",
        quality=95,
        exif=exif,
        icc_profile=ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes(),
        comment=b"Baustelle Giselherstrasse",
    )
    return buffer.getvalue()


def test_a_photo_is_turned_upright_and_loses_its_metadata() -> None:
    upload = _photo()
    # The upload does hold what must not be kept.
    before = Image.open(io.BytesIO(upload))
    assert before.getexif().get_ifd(ExifTags.IFD.GPSInfo)
    assert b"GOATPhone" in upload and b"Baustelle" in upload
    assert "icc_profile" in before.info

    normalized = images.normalize(upload)
    image = _opened(normalized.data)
    # Turned a quarter clockwise: the red left half is now on top.
    assert (normalized.width, normalized.height) == image.size == (20, 40)
    assert _near(image.getpixel((10, 5)), (255, 0, 0))
    assert _near(image.getpixel((10, 35)), (0, 0, 255))
    assert not image.getexif() and "icc_profile" not in image.info
    assert "comment" not in image.info
    for kept in (b"Exif", b"GOATPhone", b"Baustelle", b"ICC_PROFILE"):
        assert kept not in normalized.data


def test_a_transparent_background_becomes_white() -> None:
    clear = Image.new("RGBA", (30, 30), (0, 0, 0, 0))
    clear.paste((200, 0, 0, 255), (0, 0, 15, 30))
    image = _opened(images.normalize(_png(clear)).data)
    assert image.mode == "RGB"
    assert _near(image.getpixel((25, 15)), (255, 255, 255), within=6)
    assert _near(image.getpixel((5, 15)), (200, 0, 0))
    # A palette with a transparent colour, as a GIF or a small PNG has.
    palette = Image.new("P", (30, 30), 0)
    palette.putpalette([0, 0, 0, 0, 128, 0])
    palette.paste(1, (0, 0, 15, 30))
    image = _opened(images.normalize(_png(palette, transparency=0)).data)
    assert _near(image.getpixel((25, 15)), (255, 255, 255), within=6)
    assert _near(image.getpixel((5, 15)), (0, 128, 0))


def test_a_large_image_is_scaled_into_the_budget() -> None:
    normalized = images.normalize(_png(Image.new("RGB", (6000, 3000), "white")))
    assert (normalized.width, normalized.height) == (2896, 1448)
    assert normalized.width * normalized.height <= images.NORMALIZED_PIXELS
    assert len(normalized.data) <= images.NORMALIZED_BYTES
    # A long strip: its long side counts too.
    strip = images.normalize(_png(Image.new("L", (20000, 100), 255)))
    assert (strip.width, strip.height) == (8192, 41)
    # A photo is decoded small where that is enough, and still turned.
    photo = images.normalize(_photo((6000, 3000)))
    assert (photo.width, photo.height) == (1448, 2896)
    image = _opened(photo.data)
    assert _near(image.getpixel((700, 300)), (255, 0, 0))
    assert _near(image.getpixel((700, 2600)), (0, 0, 255))
    # A small one is not scaled up.
    assert images.normalize(_png(Image.new("RGB", (64, 48)))).width == 64


def png_header(width: int, height: int) -> bytes:
    """A PNG that says it is this large and holds next to nothing."""

    def chunk(kind: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body))
            + kind
            + body
            + struct.pack(">I", zlib.crc32(kind + body))
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(b"\x00" * 64))
        + chunk(b"IEND", b"")
    )


@pytest.mark.parametrize(
    "size",
    [(30_000, 30_000), (9_000, 8_000), (70_000, 10)],
    ids=["900 million pixels", "72 million pixels", "70,000 pixels wide"],
)
def test_an_image_over_the_limits_is_refused_before_it_is_decoded(
    size: tuple[int, int],
) -> None:
    started = time.monotonic()
    with pytest.raises(ImageTooLarge, match="too large"):
        images.normalize(png_header(*size))
    assert time.monotonic() - started < 1


def test_a_broken_or_other_file_is_no_image() -> None:
    whole = _photo((400, 300))
    for data in (
        b"\x89PNG\r\n\x1a\njunk",
        whole[: len(whole) // 2],
        png_header(100, 100),
        b"<svg xmlns='http://www.w3.org/2000/svg'/>",
    ):
        with pytest.raises(ImageUnreadable):
            images.normalize(data)
    # A type Pillow reads but GOAT does not take.
    bmp = io.BytesIO()
    Image.new("RGB", (4, 4)).save(bmp, "BMP")
    with pytest.raises(ImageUnreadable):
        images.normalize(bmp.getvalue())


def test_an_animation_keeps_its_first_frame() -> None:
    frames = [Image.new("RGB", (20, 20), colour) for colour in ("red", "blue")]
    buffer = io.BytesIO()
    frames[0].save(buffer, "GIF", save_all=True, append_images=frames[1:])
    image = _opened(images.normalize(buffer.getvalue()).data)
    assert _near(image.getpixel((10, 10)), (255, 0, 0))


def test_a_file_is_told_by_its_first_bytes() -> None:
    def saved(kind: str) -> bytes:
        buffer = io.BytesIO()
        Image.new("RGB", (4, 4)).save(buffer, kind)
        return buffer.getvalue()

    assert sniff(make_pdf(["eins"])) == "application/pdf"
    assert [sniff(saved(kind)) for kind in ("PNG", "JPEG", "WEBP", "GIF")] == [
        "image/png",
        "image/jpeg",
        "image/webp",
        "image/gif",
    ]
    for other in (saved("BMP"), saved("TIFF"), b"<svg/>", b"PK\x03\x04", b""):
        assert sniff(other) is None


@pytest.mark.parametrize("kind", ["PNG", "JPEG", "WEBP", "GIF"])
async def test_each_image_type_is_normalized_in_the_child(kind: str) -> None:
    # In the locked-down child: every decoder was loaded before the lock.
    buffer = io.BytesIO()
    Image.new("RGB", (300, 200), (0, 90, 160)).save(buffer, kind)
    normalized = await sandbox.normalize_image(buffer.getvalue())
    image = _opened(normalized.data)
    assert image.size == (normalized.width, normalized.height) == (300, 200)
    assert _near(image.getpixel((150, 100)), (0, 90, 160))


async def test_a_photo_with_a_profile_is_normalized_in_the_child() -> None:
    # Orientation, colour profile and transparency use code loaded on use.
    normalized = await sandbox.normalize_image(_photo())
    assert (normalized.width, normalized.height) == (20, 40)
    clear = Image.new("RGBA", (30, 30), (0, 0, 0, 0))
    image = _opened((await sandbox.normalize_image(_png(clear))).data)
    assert _near(image.getpixel((15, 15)), (255, 255, 255), within=6)
    with pytest.raises(ImageUnreadable):
        await sandbox.normalize_image(b"\x89PNG\r\n\x1a\njunk")
    # Over the limits is said as that, so the user can be told.
    with pytest.raises(ImageTooLarge, match="too large"):
        await sandbox.normalize_image(png_header(70_000, 10))
