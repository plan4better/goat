"""Running a lookup script the model wrote in nsjail, with no network
(``assistant.tools.lookup_script``).

The script is Python the model wrote, so it is treated as untrusted code: it
runs in a jail with no network, a read-only file system (a small tmpfs for
``/tmp``), no environment and tight limits. The only way out is two pipes:
newline-delimited JSON on the child's stdin and stdout. The child asks the
service to run one of GOAT's read tools (``{"call": name, "args": {...}}``);
the service checks, runs and answers (``{"ok": result}`` or
``{"error": message}``). The script's own ``print`` output is collected inside
the child and comes back once, at the end (``{"done": true, "output": ...,
"error": ...}``).

This module holds the protocol, the limits and the jail's command line. It
knows nothing of tools: ``run_script`` hands each call to a function the
caller gives it. It never starts the script without nsjail: the interpreter
alone is only used where a caller passes its own ``Spawn`` (the tests).
"""

import asyncio
import contextlib
import json
import logging
import math
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

#: Calls to GOAT's tools one script may make; the next is refused.
MAX_CALLS = 30
#: Wall clock of one script, in seconds, the tools' own time included: past it
#: the jail is killed.
TIMEOUT_SECONDS = 25.0
#: The jail's own limit, a backstop behind ``TIMEOUT_SECONDS``.
JAIL_TIME_LIMIT_SECONDS = 30
#: What the script's ``print`` output may hold: the child stops collecting
#: here, so a script printing without end fills nothing but this.
MAX_OUTPUT_CHARS = 64_000
#: The longest line either side reads (a tool's result, the final answer).
MAX_LINE_BYTES = 2 * 1024 * 1024
#: A traceback as the child reports it.
MAX_ERROR_CHARS = 2_000
#: Calls made after ``MAX_CALLS`` that are refused before the run is ended.
EXTRA_REFUSED_CALLS = 5
#: How much of the jail's stderr is kept for the log.
MAX_STDERR_BYTES = 4_096
#: How long a jail that was told to stop gets before it is killed.
STOP_GRACE_SECONDS = 2.0

#: Limits inside the jail: address space (MB, per process), CPU seconds, the
#: size of a file written (MB, only ``/tmp``, in memory), open files, and
#: processes. The process limit counts the jail's own user in its user
#: namespace (kernel 5.14 and later), so a fork bomb stops at it, and with
#: the address space it bounds the jail's memory.
RLIMIT_AS_MB = 512
RLIMIT_CPU_SECONDS = 20
RLIMIT_FSIZE_MB = 1
RLIMIT_NOFILE = 32
RLIMIT_NPROC = 8
#: nsjail's exit status when it could not set the jail up (its own failure).
JAIL_SETUP_FAILED = 255
#: A size for the jail's ``/tmp``, in bytes.
TMP_SIZE_BYTES = 4 * 1024 * 1024
#: The user and group the script runs as inside the jail.
JAIL_ID = 99999

#: The child's program (``python -I -c``). The ``goat`` module's functions are
#: named by the caller (``bootstrap``); each calls the service with its own
#: name, and the mapping to tools is the caller's (``lookup_script``).
BOOTSTRAP = r'''
import io, json, os, sys, traceback, types

MAX_OUTPUT = __MAX_OUTPUT__
MAX_ERROR = __MAX_ERROR__
FUNCTIONS = __FUNCTIONS__

# The protocol keeps the real stdin and stdout; the script gets an empty
# stdin, and its stdout (also writes to file descriptor 1) goes elsewhere.
_in = sys.stdin
_out = os.fdopen(os.dup(1), "w", encoding="utf-8", buffering=1)
os.dup2(2, 1)
sys.stdin = io.StringIO("")


class _Buffer(io.TextIOBase):
    def __init__(self):
        self.parts = []
        self.size = 0
        self.cut = False

    def writable(self):
        return True

    def write(self, text):
        room = MAX_OUTPUT - self.size
        if len(text) > room:
            text = text[: max(room, 0)]
            self.cut = True
        self.parts.append(text)
        self.size += len(text)
        return len(text)

    def getvalue(self):
        return "".join(self.parts)


def _send(message):
    _out.write(json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n")
    _out.flush()


class ToolError(Exception):
    """A call GOAT refused or that failed; the message says why."""


def call(tool, /, **kwargs):
    _send({"call": tool, "args": kwargs})
    line = _in.readline()
    if not line:
        raise ToolError("the service closed the connection")
    answer = json.loads(line)
    if "error" in answer:
        raise ToolError(answer["error"])
    return answer["ok"]


def _function(tool):
    def run(**kwargs):
        return call(tool, **kwargs)

    run.__name__ = tool
    run.__doc__ = "Calls the read tool " + tool + " with keyword arguments."
    return run


goat = types.ModuleType("goat")
goat.ToolError = ToolError
goat.call = call
for _name in FUNCTIONS:
    setattr(goat, _name, _function(_name))
sys.modules["goat"] = goat

_request = json.loads(_in.readline())
_buffer = _Buffer()
sys.stdout = _buffer
_error = None
try:
    exec(compile(_request["code"], "<script>", "exec"), {"__name__": "__script__", "goat": goat})
except SystemExit:
    pass
except BaseException as exc:
    frames = [f for f in traceback.extract_tb(exc.__traceback__) if f.filename == "<script>"]
    lines = ["Traceback (most recent call last):\n"] if frames else []
    lines += traceback.format_list(frames)
    lines += traceback.format_exception_only(type(exc), exc)
    _error = "".join(lines)[-MAX_ERROR:]
sys.stdout = sys.__stdout__
_send({"done": True, "output": _buffer.getvalue(), "error": _error})
'''


def bootstrap(functions: tuple[str, ...]) -> str:
    """The bootstrap with the limits and the names of the ``goat`` functions
    filled in."""
    return (
        BOOTSTRAP.replace("__MAX_OUTPUT__", str(MAX_OUTPUT_CHARS))
        .replace("__MAX_ERROR__", str(MAX_ERROR_CHARS))
        .replace("__FUNCTIONS__", repr(list(functions)))
    )


@dataclass(frozen=True)
class SandboxConfig:
    """Where nsjail and the interpreter inside the jail are
    (``ASSISTANT_SANDBOX_*``)."""

    nsjail: str
    library_path: str = ""
    python: str = "/usr/bin/python3"


def jail_command(config: SandboxConfig, program: str) -> list[str]:
    """The command line that runs ``python -I -c program`` in nsjail.

    One run (``-Mo``), no network (nsjail's default: a network namespace with
    only a loopback interface), a read-only system and a tmpfs ``/tmp`` as
    working directory, no user's environment, no ``/proc``, one CPU."""
    return [
        config.nsjail,
        "-Mo",
        "-q",
        "--user",
        str(JAIL_ID),
        "--group",
        str(JAIL_ID),
        "--time_limit",
        str(JAIL_TIME_LIMIT_SECONDS),
        "--max_cpus",
        "1",
        "--rlimit_as",
        str(RLIMIT_AS_MB),
        "--rlimit_cpu",
        str(RLIMIT_CPU_SECONDS),
        "--rlimit_fsize",
        str(RLIMIT_FSIZE_MB),
        "--rlimit_nofile",
        str(RLIMIT_NOFILE),
        "--rlimit_core",
        "0",
        "--rlimit_nproc",
        str(RLIMIT_NPROC),
        "--disable_proc",
        "-R",
        "/usr",
        "-R",
        "/lib",
        "-R",
        "/lib64",
        "-R",
        "/bin",
        # A tmpfs of TMP_SIZE_BYTES on /tmp: this nsjail has no --tmpfs_size,
        # so the size goes in as a mount option.
        "-m",
        f"none:/tmp:tmpfs:size={TMP_SIZE_BYTES}",
        "-D",
        "/tmp",
        "-E",
        "LANG=C.UTF-8",
        "-E",
        "PYTHONIOENCODING=utf-8",
        "--",
        config.python,
        "-I",
        "-c",
        program,
    ]


def jail_environment(config: SandboxConfig) -> dict[str, str]:
    """The environment nsjail itself starts with (not the script's): only the
    library path its binary may need."""
    return {"LD_LIBRARY_PATH": config.library_path} if config.library_path else {}


#: Starts the child: a process with pipes for stdin and stdout.
Spawn = Callable[[], Awaitable[asyncio.subprocess.Process]]


def jail_spawn(config: SandboxConfig, functions: tuple[str, ...]) -> Spawn:
    """Starts the jail. The only way to run a script outside tests."""
    command = jail_command(config, bootstrap(functions))
    environment = jail_environment(config)

    async def spawn() -> asyncio.subprocess.Process:
        return await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=environment,
            limit=MAX_LINE_BYTES,
        )

    return spawn


class CallRefused(Exception):  # noqa: N818
    """Raised by the function that runs a call when it is refused or failed:
    the script gets the message as ``goat.ToolError``."""


#: Runs one call of the script and returns its result as JSON data.
HandleCall = Callable[[str, dict[str, Any]], Awaitable[Any]]


@dataclass
class CallNote:
    name: str
    ok: bool
    ms: int


@dataclass
class ScriptRun:
    """What a script did. ``error`` is its traceback or why it was stopped;
    ``sandbox_failed`` says the jail itself did not work (it did not start, or
    spoke out of protocol), which is not the script's doing."""

    output: str = ""
    error: str | None = None
    calls: list[CallNote] = field(default_factory=list)
    sandbox_failed: bool = False


class _ProtocolError(Exception):
    pass


class _EndedError(_ProtocolError):
    """The child ended without its result: the script exited, or a limit
    (CPU, memory, processes) killed it, or the jail never started."""


async def _read_stderr(stream: asyncio.StreamReader | None, kept: bytearray) -> None:
    """Keeps the start of the jail's stderr for the log and drops the rest."""
    if stream is None:
        return
    try:
        while chunk := await stream.read(1024):
            if len(kept) < MAX_STDERR_BYTES:
                kept.extend(chunk[: MAX_STDERR_BYTES - len(kept)])
    except (asyncio.CancelledError, Exception):  # noqa: BLE001
        return


async def _send(proc: asyncio.subprocess.Process, message: Mapping[str, Any]) -> None:
    assert proc.stdin is not None
    line = json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n"
    proc.stdin.write(line.encode())
    await proc.stdin.drain()


async def _read(proc: asyncio.subprocess.Process) -> dict[str, Any]:
    assert proc.stdout is not None
    try:
        line = await proc.stdout.readline()
    except ValueError as exc:  # a line past MAX_LINE_BYTES
        raise _ProtocolError("a line longer than the limit") from exc
    if not line:
        raise _EndedError("the sandbox ended without a result")
    try:
        message = json.loads(line)
    except ValueError as exc:
        raise _ProtocolError("a line that is not JSON") from exc
    if not isinstance(message, dict):
        raise _ProtocolError("a line that is not an object")
    return message


async def _converse(
    proc: asyncio.subprocess.Process,
    code: str,
    handle: HandleCall,
    result: ScriptRun,
    max_calls: int,
) -> None:
    await _send(proc, {"code": code})
    refused_past_limit = 0
    while True:
        message = await _read(proc)
        if message.get("done") is True:
            output, error = message.get("output"), message.get("error")
            if not isinstance(output, str) or not (
                error is None or isinstance(error, str)
            ):
                raise _ProtocolError("a result of the wrong shape")
            result.output = output
            result.error = error[:MAX_ERROR_CHARS] if error else None
            return
        name, args = message.get("call"), message.get("args")
        if not isinstance(name, str) or not isinstance(args, dict) or len(message) != 2:
            raise _ProtocolError("a message that is neither a call nor the result")
        if len(result.calls) >= max_calls:
            refused_past_limit += 1
            if refused_past_limit > EXTRA_REFUSED_CALLS:
                result.error = (
                    f"The script kept calling past the limit of {max_calls} "
                    "calls and was stopped."
                )
                return
            await _send(
                proc,
                {
                    "error": f"At most {max_calls} calls per script: this one was not run."
                },
            )
            continue
        started = time.monotonic()
        try:
            answer: dict[str, Any] = {"ok": await handle(name, args)}
        except CallRefused as exc:
            answer = {"error": str(exc)}
        result.calls.append(
            CallNote(name, "ok" in answer, int((time.monotonic() - started) * 1000))
        )
        await _send(proc, answer)


async def _stop(proc: asyncio.subprocess.Process) -> None:
    """Ends the child: asked to stop first, killed when it does not."""
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), STOP_GRACE_SECONDS)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()


async def run_script(
    code: str,
    handle: HandleCall,
    spawn: Spawn,
    *,
    max_calls: int = MAX_CALLS,
    timeout: float = TIMEOUT_SECONDS,
) -> ScriptRun:
    """Runs ``code`` in a child ``spawn`` starts, answering its calls with
    ``handle``; never raises for what the child does."""
    result = ScriptRun()
    try:
        proc = await spawn()
    except OSError as exc:
        logger.error("The lookup sandbox did not start: %s", exc)
        result.error = "The sandbox could not be started."
        result.sandbox_failed = True
        return result
    stderr = bytearray()
    reader = asyncio.create_task(_read_stderr(proc.stderr, stderr))
    try:
        async with asyncio.timeout(timeout):
            await _converse(proc, code, handle, result, max_calls)
    except TimeoutError:
        result.error = (
            f"The script took longer than {math.floor(timeout)} s and was stopped."
        )
    except _EndedError as exc:
        # A script that exited or was killed by a limit is the script's doing;
        # only a jail that could not be set up is the sandbox's.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(proc.wait(), STOP_GRACE_SECONDS)
        if proc.returncode == JAIL_SETUP_FAILED:
            result.error = "The sandbox failed."
            result.sandbox_failed = True
            logger.error(
                "The lookup sandbox failed: %s; stderr: %s",
                exc,
                bytes(stderr).decode("utf-8", "replace"),
            )
        else:
            result.error = (
                "The script ended without its result: it exited, or a limit "
                "(CPU time, memory, processes) stopped it."
            )
    except _ProtocolError as exc:
        result.error = "The sandbox failed."
        result.sandbox_failed = True
        logger.error(
            "The lookup sandbox failed: %s; stderr: %s",
            exc,
            bytes(stderr).decode("utf-8", "replace"),
        )
    except (BrokenPipeError, ConnectionResetError):
        result.error = "The sandbox failed."
        result.sandbox_failed = True
        logger.error(
            "The lookup sandbox closed its input; stderr: %s",
            bytes(stderr).decode("utf-8", "replace"),
        )
    finally:
        await _stop(proc)
        await reader
    return result
