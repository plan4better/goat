"""The child process that reads an attached file for ``documents.sandbox``.

Started fresh for every task, with an environment that holds no secrets. It
loads the libraries it needs, then locks itself in before it reads a byte of
the file, so a crafted PDF or image that takes over PDFium or Pillow lands in
a process that can do next to nothing:

- resource limits: memory beyond what the libraries took, CPU time, no files
  written, few open files;
- Landlock (Linux 5.13+; network rules 6.7+): reading only the Python and
  library folders, writing nowhere, no TCP connections;
- seccomp: no sockets, no new processes, threads or programs, no signals to
  other processes, no debugging of other processes, no mounts or namespaces.

Each part is applied where the kernel offers it and reported back
(``enforced``), so the parent can say what protects it. The file comes on
stdin after a one-line JSON header; the result goes to stdout as JSON, which
the parent reads as untrusted data (never pickle: a taken-over child could
answer with anything).
"""

import base64
import ctypes
import json
import os
import platform
import resource
import struct
import sys
from typing import Any

# Loaded before the lock: a lazy import after it may not find its files.
import pypdfium2  # noqa: F401

from assistant.documents import images, pdf
from assistant.documents.errors import ImageTooLarge, ImageUnreadable, PdfUnreadable

#: Bytes of the header line, and of the file read after it.
MAX_HEADER = 64 * 1024
MAX_INPUT = 64 * 1024 * 1024

# -- resource limits -----------------------------------------------------------

#: Added to the memory a task may take where /proc does not say how much
#: address space the process holds already (579 MB on x86_64, most of it
#: reserved by the libraries and never used).
_ADDRESS_SPACE_MB = 1024


def _address_space() -> int:
    """Bytes of address space the process holds now, the libraries loaded."""
    try:
        with open("/proc/self/statm", encoding="ascii") as statm:
            return int(statm.read().split()[0]) * resource.getpagesize()
    except (OSError, ValueError, IndexError):
        return _ADDRESS_SPACE_MB * 1024 * 1024


def _limit(memory_mb: int, cpu_seconds: int) -> None:
    for kind, value in (
        # The limit the kernel offers is on address space, not on memory in
        # use: what the process holds now and the task's memory on top.
        (resource.RLIMIT_AS, _address_space() + memory_mb * 1024 * 1024),
        (resource.RLIMIT_CPU, cpu_seconds),
        # Pipes are not files: stdin and stdout still work.
        (resource.RLIMIT_FSIZE, 0),
        (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_NOFILE, 32),
    ):
        resource.setrlimit(kind, (value, value))


# -- Landlock -------------------------------------------------------------------

_libc = ctypes.CDLL(None, use_errno=True)
_CREATE_RULESET, _ADD_RULE, _RESTRICT_SELF = 444, 445, 446  # all architectures
_RULE_PATH_BENEATH = 1
_PR_SET_NO_NEW_PRIVS = 38
_EXECUTE, _READ_FILE, _READ_DIR = 1 << 0, 1 << 2, 1 << 3
#: File access rights per Landlock ABI: 13 rights in ABI 1, REFER in 2,
#: TRUNCATE in 3, IOCTL_DEV in 5.
_FS_RIGHTS = {1: (1 << 13) - 1, 2: (1 << 14) - 1, 3: (1 << 15) - 1, 5: (1 << 16) - 1}
_NET_BIND_TCP, _NET_CONNECT_TCP = 1 << 0, 1 << 1
_SCOPE_ABSTRACT_UNIX, _SCOPE_SIGNAL = 1 << 0, 1 << 1


def _landlock_abi() -> int:
    abi: int = _libc.syscall(_CREATE_RULESET, None, 0, 1)
    return abi if abi > 0 else 0


def _readable_roots() -> list[str]:
    """Folders the child may still read: Python and the packages it loaded,
    for an import that only happens on use. Nothing else: not the home
    folder, not /proc, not the files of the service."""
    roots = {sys.prefix, sys.base_prefix, sys.exec_prefix, "/usr/lib", "/lib"}
    for module in (pdf, images, pypdfium2):
        roots.add(
            os.path.dirname(os.path.dirname(os.path.abspath(module.__file__ or "")))
        )
    return sorted(root for root in roots if os.path.isdir(root))


def _landlock() -> int:
    """Locks the process to reading ``_readable_roots``; the ABI applied, 0
    where the kernel has no Landlock."""
    abi = _landlock_abi()
    if abi == 0:
        return 0
    fs = _FS_RIGHTS[max(v for v in _FS_RIGHTS if v <= abi)]
    fields = [fs]
    if abi >= 4:
        fields.append(_NET_BIND_TCP | _NET_CONNECT_TCP)
    if abi >= 6:
        fields.append(_SCOPE_ABSTRACT_UNIX | _SCOPE_SIGNAL)
    attr = struct.pack(f"{len(fields)}Q", *fields)
    ruleset = _libc.syscall(_CREATE_RULESET, attr, len(attr), 0)
    if ruleset < 0:
        raise OSError(ctypes.get_errno(), "landlock_create_ruleset failed")
    try:
        for root in _readable_roots():
            fd = os.open(root, os.O_PATH | os.O_CLOEXEC)
            try:
                rule = struct.pack("=Qi", _EXECUTE | _READ_FILE | _READ_DIR, fd)
                if _libc.syscall(_ADD_RULE, ruleset, _RULE_PATH_BENEATH, rule, 0) != 0:
                    raise OSError(ctypes.get_errno(), f"landlock rule for {root}")
            finally:
                os.close(fd)
        if _libc.syscall(_RESTRICT_SELF, ruleset, 0) != 0:
            raise OSError(ctypes.get_errno(), "landlock_restrict_self failed")
    finally:
        os.close(ruleset)
    return abi


# -- seccomp --------------------------------------------------------------------

_AUDIT_ARCH = {"x86_64": 0xC000003E, "aarch64": 0xC00000B7}
#: System calls the child never needs, by architecture and by what they are
#: for. Landlock stops TCP alone, and signals only from ABI 6 on: the rest of
#: both is stopped here.
_DENIED: dict[str, dict[str, int]] = {
    "x86_64": {
        # sockets of any kind
        "socket": 41,
        "connect": 42,
        "accept": 43,
        "bind": 49,
        "listen": 50,
        "socketpair": 53,
        "accept4": 288,
        # new processes, threads and programs
        "clone": 56,
        "fork": 57,
        "vfork": 58,
        "execve": 59,
        "execveat": 322,
        "clone3": 435,
        # signals to, and debugging of, other processes (the service is one)
        "kill": 62,
        "tkill": 200,
        "tgkill": 234,
        "rt_sigqueueinfo": 129,
        "rt_tgsigqueueinfo": 297,
        "pidfd_send_signal": 424,
        "pidfd_open": 434,
        "pidfd_getfd": 438,
        "ptrace": 101,
        "process_vm_readv": 310,
        "process_vm_writev": 311,
        # mounts, namespaces, another root
        "personality": 135,
        "pivot_root": 155,
        "chroot": 161,
        "mount": 165,
        "umount2": 166,
        "unshare": 272,
        "setns": 308,
        # kernel modules, keys, BPF, tracing
        "init_module": 175,
        "delete_module": 176,
        "kexec_load": 246,
        "finit_module": 313,
        "add_key": 248,
        "request_key": 249,
        "keyctl": 250,
        "bpf": 321,
        "perf_event_open": 298,
        "userfaultfd": 323,
        # io_uring does file and network work past this filter
        "io_uring_setup": 425,
        "io_uring_enter": 426,
        "io_uring_register": 427,
    },
    "aarch64": {
        "socket": 198,
        "socketpair": 199,
        "bind": 200,
        "listen": 201,
        "accept": 202,
        "connect": 203,
        "accept4": 242,
        "clone": 220,
        "execve": 221,
        "execveat": 281,
        "clone3": 435,
        "kill": 129,
        "tkill": 130,
        "tgkill": 131,
        "rt_sigqueueinfo": 138,
        "rt_tgsigqueueinfo": 240,
        "pidfd_send_signal": 424,
        "pidfd_open": 434,
        "pidfd_getfd": 438,
        "ptrace": 117,
        "process_vm_readv": 270,
        "process_vm_writev": 271,
        "personality": 92,
        "pivot_root": 41,
        "chroot": 51,
        "mount": 40,
        "umount2": 39,
        "unshare": 97,
        "setns": 268,
        "init_module": 105,
        "delete_module": 106,
        "kexec_load": 104,
        "finit_module": 273,
        "add_key": 217,
        "request_key": 218,
        "keyctl": 219,
        "bpf": 280,
        "perf_event_open": 241,
        "userfaultfd": 282,
        "io_uring_setup": 425,
        "io_uring_enter": 426,
        "io_uring_register": 427,
    },
}
_LD_W_ABS, _JEQ_K, _JGE_K, _RET_K = 0x20, 0x15, 0x35, 0x06
_RET_ALLOW, _RET_KILL = 0x7FFF0000, 0x80000000
_RET_EPERM = 0x00050000 | 1


class _SockFprog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]


def _seccomp() -> bool:
    """Installs the filter; False on an architecture it has no table for."""
    machine = platform.machine()
    if machine not in _DENIED:
        return False
    denied = sorted(_DENIED[machine].values())
    code: list[tuple[int, int, int, int]] = [
        (_LD_W_ABS, 0, 0, 4),  # the architecture
        (_JEQ_K, 1, 0, _AUDIT_ARCH[machine]),
        (_RET_K, 0, 0, _RET_KILL),
        (_LD_W_ABS, 0, 0, 0),  # the system call's number
    ]
    if machine == "x86_64":
        # x32 calls, a second numbering on the same architecture: refused.
        code.append((_JGE_K, len(denied) + 1, 0, 0x40000000))
    for index, number in enumerate(denied):
        # On a match, jump over the rest of the list and the allow.
        code.append((_JEQ_K, len(denied) - index, 0, number))
    code.append((_RET_K, 0, 0, _RET_ALLOW))
    code.append((_RET_K, 0, 0, _RET_EPERM))
    raw = b"".join(struct.pack("HBBI", *instruction) for instruction in code)
    buffer = ctypes.create_string_buffer(raw)
    program = _SockFprog(len(code), ctypes.addressof(buffer))
    # PR_SET_SECCOMP, SECCOMP_MODE_FILTER
    if _libc.prctl(22, 2, ctypes.byref(program), 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "seccomp filter refused")
    return True


def lock_down(memory_mb: int, cpu_seconds: int) -> dict[str, Any]:
    _limit(memory_mb, cpu_seconds)
    if _libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "no_new_privs refused")
    return {"landlock": _landlock(), "seccomp": _seccomp()}


# -- tasks ------------------------------------------------------------------------


def _b64(data: bytes | None) -> str | None:
    return None if data is None else base64.b64encode(data).decode("ascii")


def _run(task: str, params: dict[str, Any], data: bytes) -> Any:
    if task == "read_pages":
        return [
            {
                "number": page.number,
                "text": page.text,
                "needs_ocr": page.needs_ocr,
                "text_images": list(page.text_images),
            }
            for page in pdf.read_pages(data, int(params["max_pages"]))
        ]
    if task == "scans":
        scans = [(int(n), None if p is None else int(p)) for n, p in params["scans"]]
        return [_b64(png) for png in pdf.scan_pngs(data, scans)]
    if task == "normalize_image":
        image = images.normalize(data)
        return {"data": _b64(image.data), "width": image.width, "height": image.height}
    raise ValueError(f"unknown task {task!r}")


def main() -> None:
    memory_mb, cpu_seconds = int(sys.argv[1]), int(sys.argv[2])
    out = sys.stdout
    try:
        enforced = lock_down(memory_mb, cpu_seconds)
    except OSError as exc:
        out.write(json.dumps({"ok": False, "error": "lockdown", "message": str(exc)}))
        return
    header = json.loads(sys.stdin.buffer.readline(MAX_HEADER))
    data = sys.stdin.buffer.read(MAX_INPUT + 1)
    try:
        if len(data) > MAX_INPUT:
            raise ImageUnreadable("The file is too large.")
        result = _run(str(header["task"]), dict(header.get("params") or {}), data)
        answer: dict[str, Any] = {"ok": True, "enforced": enforced, "result": result}
    except (PdfUnreadable, ImageUnreadable) as exc:
        answer = {
            "ok": False,
            "enforced": enforced,
            "error": "too_large" if isinstance(exc, ImageTooLarge) else "unreadable",
            "message": str(exc),
        }
    except MemoryError:
        answer = {
            "ok": False,
            "enforced": enforced,
            "error": "memory",
            "message": "out of memory",
        }
    out.write(json.dumps(answer))


if __name__ == "__main__":
    main()
