"""Reading attached files in a locked-down child process
(``documents.sandbox_worker``), never in the service itself.

The service holds what an attacker wants: the database credentials, the model
API keys, the sign-ins of the users of running answers. PDFium and Pillow are
large C libraries reading files anyone can upload. So each read starts a
fresh child process with no secrets in its environment, which locks itself in
(limits, Landlock, seccomp) before it reads the file, and is killed when it
takes too long. Its answer is JSON, checked here like any untrusted input.

The cost is the child's start and the file's way through a pipe: about 0.2 s
for a small file (``read_pages`` of a 4.5 MB plan sheet: 1.35 s in a process
with the library loaded, 1.65 s here). This is not the sandbox for code
someone else wrote: that needs a kernel of its own (gVisor), see the
assistant README.
"""

import asyncio
import base64
import binascii
import json
import logging
import sys
import weakref
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from assistant.documents.errors import ImageTooLarge, ImageUnreadable, PdfUnreadable

logger = logging.getLogger(__name__)

#: How the child is started, after the interpreter: -I keeps the service's
#: PYTHON* variables, the user's site-packages and the current folder out.
WORKER: tuple[str, ...] = ("-I", "-B", "-m", "assistant.documents.sandbox_worker")
#: Memory a task may take, on top of what the child holds once its libraries
#: are loaded, and its CPU time; past either it is killed. Measured: 480 MB
#: for a 49 MB planning report, 700 MB for an image of 64 million pixels with
#: transparency (``documents.images``), 140 MB for a plan sheet.
MEMORY_MB = 768
CPU_SECONDS = 90
#: How long the parent waits for one task.
TIMEOUT_SECONDS = 120.0
#: Children at once: each may take ``MEMORY_MB``, which the container's
#: memory limit should leave room for (the Helm chart's and the Compose
#: bundle's do). Where it does not, a child gets what is left (``_memory_mb``).
CONCURRENCY = 2
#: Of the memory the container has left, this much stays the service's; a
#: child gets at least ``MIN_MEMORY_MB``, enough to start and to say it failed.
RESERVE_MB = 128
MIN_MEMORY_MB = 64
#: Where a container reads its own memory limit and use (cgroup v2).
CGROUP = Path("/sys/fs/cgroup")
#: The largest answer read back (ten rendered scans fit several times over)
#: and the most of the child's error output kept: a child writing more is
#: stopped, so it cannot fill the service's memory instead of its own.
MAX_OUTPUT = 256 * 1024 * 1024
MAX_ERROR_OUTPUT = 64 * 1024
#: The largest normalized image taken: twice what ``documents.images`` aims at.
MAX_NORMALIZED_BYTES = 8 * 1024 * 1024
#: The child's whole environment: nothing of the service's.
ENVIRONMENT = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}

NONSENSE = "The file reader answered nonsense."

#: One limit per event loop: a semaphore belongs to the loop it waited in.
_limits: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = (
    weakref.WeakKeyDictionary()
)
_reported = False


class SandboxFailed(RuntimeError):  # noqa: N818
    """The child crashed, ran out of time or memory, or answered nonsense."""


@dataclass(frozen=True)
class Page:
    """A page as the child read it (``documents.pdf.PdfPage``, what of it
    the service stores)."""

    number: int
    text: str
    needs_ocr: bool
    text_images: tuple[int, ...]


@dataclass(frozen=True)
class Normalized:
    data: bytes
    width: int
    height: int


def _semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    limit = _limits.get(loop)
    if limit is None:
        limit = _limits[loop] = asyncio.Semaphore(CONCURRENCY)
    return limit


def _report(enforced: Any) -> None:
    """Says once per process what protects the child, loudly if not all."""
    global _reported
    if _reported or not isinstance(enforced, dict):
        return
    _reported = True
    landlock = enforced.get("landlock")
    seccomp = enforced.get("seccomp")
    if isinstance(landlock, int) and landlock >= 4 and seccomp is True:
        logger.info(
            "Attached files are read in a sandbox: Landlock ABI %s, seccomp", landlock
        )
    else:
        logger.warning(
            "Attached files are read in a child process with limits, but the kernel "
            "does not give it full protection (Landlock ABI %s, seccomp %s; Landlock "
            "4 needs Linux 6.7)",
            landlock,
            seccomp,
        )


def _inactive_file(used: int) -> int:
    """``inactive_file`` of the container's ``memory.stat``, in bytes; 0 where
    it cannot be read or is more than ``used``."""
    try:
        stat = (CGROUP / "memory.stat").read_text()
    except OSError:
        return 0
    for line in stat.splitlines():
        key, _, value = line.partition(" ")
        if key == "inactive_file":
            try:
                inactive = int(value)
            except ValueError:
                return 0
            return inactive if 0 <= inactive <= used else 0
    return 0


def _memory_mb() -> int:
    """``MEMORY_MB``, or less where the service's container has not that much
    left for every child at once: a file that needs more than is left fails
    to be read, rather than the container being killed with every running
    answer in it."""
    try:
        limit = int((CGROUP / "memory.max").read_text())
        used = int((CGROUP / "memory.current").read_text())
    except (OSError, ValueError):
        # No limit ("max"), no container, or cgroup v1.
        return MEMORY_MB
    # memory.current counts the page cache too; its inactive file pages are
    # dropped by the kernel when memory runs short, so they count as left, as
    # container tooling counts a working set.
    used -= _inactive_file(used)
    share = ((limit - used) // (1024 * 1024) - RESERVE_MB) // CONCURRENCY
    return max(MIN_MEMORY_MB, min(MEMORY_MB, share))


async def _feed(process: asyncio.subprocess.Process, *parts: bytes) -> None:
    stdin = process.stdin
    if stdin is None:
        return
    try:
        for part in parts:
            stdin.write(part)
        await stdin.drain()
    except (BrokenPipeError, ConnectionResetError):
        # The child ended before it read everything: its answer says why.
        pass
    finally:
        stdin.close()


async def _read(
    process: asyncio.subprocess.Process, stream: asyncio.StreamReader | None, most: int
) -> bytes:
    """What the child wrote to ``stream``; a child that writes more than
    ``most`` bytes is killed, and what was read is longer than ``most``."""
    data = bytearray()
    while stream is not None and (chunk := await stream.read(1 << 16)):
        data += chunk
        if len(data) > most:
            process.kill()
            break
    return bytes(data)


async def _exchange(
    process: asyncio.subprocess.Process, *parts: bytes
) -> tuple[bytes, bytes]:
    out, err, _ = await asyncio.gather(
        _read(process, process.stdout, MAX_OUTPUT),
        _read(process, process.stderr, MAX_ERROR_OUTPUT),
        _feed(process, *parts),
    )
    await process.wait()
    return out, err


async def run(task: str, params: dict[str, Any], data: bytes) -> Any:
    """The child's result for ``task``. Raises ``PdfUnreadable`` or
    ``ImageUnreadable`` for a file it cannot read (``ImageTooLarge`` for an
    image over the limits), ``SandboxFailed`` for anything else."""
    header = json.dumps({"task": task, "params": params}).encode() + b"\n"
    async with _semaphore():
        try:
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                *WORKER,
                str(_memory_mb()),
                str(CPU_SECONDS),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=ENVIRONMENT,
                cwd="/",
            )
        except OSError as exc:
            logger.warning("The file reader could not be started: %s", exc)
            raise SandboxFailed("The file could not be read.") from exc
        try:
            out, err = await asyncio.wait_for(
                _exchange(process, header, data), TIMEOUT_SECONDS
            )
        except TimeoutError as exc:
            raise SandboxFailed(
                f"Reading the file took over {TIMEOUT_SECONDS:.0f} s."
            ) from exc
        finally:
            # Timed out, or the request that waited for it was cancelled.
            if process.returncode is None:
                process.kill()
                await process.wait()
    if len(out) > MAX_OUTPUT:
        raise SandboxFailed("The reader answered with too much data.")
    try:
        answer = json.loads(out)
    except ValueError as exc:
        # Killed by a limit, crashed, or taken over: its last words say which.
        logger.warning(
            "The file reader ended with code %s: %s",
            process.returncode,
            err.decode("utf-8", "replace")[-500:],
        )
        raise SandboxFailed("The file could not be read.") from exc
    if not isinstance(answer, dict):
        raise SandboxFailed(NONSENSE)
    _report(answer.get("enforced"))
    if answer.get("ok") is True:
        return answer.get("result")
    message = str(answer.get("message") or "The file could not be read.")[:300]
    if answer.get("error") == "too_large":
        raise ImageTooLarge(message)
    if answer.get("error") == "unreadable":
        if task == "normalize_image":
            raise ImageUnreadable(message)
        raise PdfUnreadable(message)
    logger.warning("The file reader failed (%s): %s", answer.get("error"), message)
    raise SandboxFailed(message)


def _text(value: Any) -> str:
    """Text as the database stores it: no NUL, no half of a surrogate pair."""
    return str(value).replace("\x00", "").encode("utf-8", "ignore").decode("utf-8")


def _bytes(value: Any) -> bytes | None:
    if value is None:
        return None
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, TypeError, ValueError) as exc:
        raise SandboxFailed(NONSENSE) from exc


async def read_pages(data: bytes, max_pages: int) -> list[Page]:
    result = await run("read_pages", {"max_pages": max_pages}, data)
    try:
        pages = [
            Page(
                number=int(page["number"]),
                text=_text(page["text"]),
                needs_ocr=bool(page["needs_ocr"]),
                text_images=tuple(int(p) for p in page["text_images"]),
            )
            for page in result
        ]
    except (KeyError, TypeError, ValueError) as exc:
        raise SandboxFailed(NONSENSE) from exc
    # Pages are stored and read by their number: 1, 2, 3, ... and nothing else.
    if [page.number for page in pages] != list(range(1, len(pages) + 1)) or any(
        position < 0 for page in pages for position in page.text_images
    ):
        raise SandboxFailed(NONSENSE)
    return pages


async def scan_pngs(
    data: bytes, scans: list[tuple[int, int | None]]
) -> list[bytes | None]:
    result = await run("scans", {"scans": scans}, data)
    if not isinstance(result, list) or len(result) != len(scans):
        raise SandboxFailed(NONSENSE)
    pngs = [_bytes(item) for item in result]
    # Only PNGs go on to the model.
    return [
        png if png and png.startswith(b"\x89PNG\r\n\x1a\n") else None for png in pngs
    ]


async def normalize_image(data: bytes) -> Normalized:
    result = await run("normalize_image", {}, data)
    try:
        image = _bytes(result["data"])
        width, height = int(result["width"]), int(result["height"])
    except (KeyError, TypeError, ValueError) as exc:
        raise SandboxFailed(NONSENSE) from exc
    if (
        not image
        or not image.startswith(b"\xff\xd8\xff")
        or len(image) > MAX_NORMALIZED_BYTES
    ):
        raise SandboxFailed(NONSENSE)
    return Normalized(image, width, height)
