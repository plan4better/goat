# py311
"""What a job on the tools worker can see of the worker and of other jobs.

sandbox-check.sh deploys this as f/goat/sandbox_probe and runs it twice: the
first run leaves a marker in a directory of its own under /tmp, outside its
job directory, and returns that directory as ``tmp``; the second gets it as
``peer_dir`` and reports whether the marker is still there. Standard library
only, so Windmill's dependency job has nothing to install.
"""

import os
import resource
import tempfile

MARKER = "marker"


def _read(path: str) -> str | None:
    try:
        with open(path, "rb") as f:
            return f.read().decode(errors="replace")
    except OSError:
        return None


def _limit(name: str) -> list[int]:
    return list(resource.getrlimit(getattr(resource, name)))


def main(peer_dir: str = "") -> dict:
    tmp = tempfile.mkdtemp(prefix="goat-probe-", dir="/tmp")
    with open(os.path.join(tmp, MARKER), "w") as f:
        f.write("left by an earlier job")

    # The worker's own environment holds its Windmill database URL, which is
    # never whitelisted: a job that reads it reads the worker's process.
    worker_environ = _read("/proc/1/environ") or ""
    return {
        "env_names": sorted(os.environ),
        "can_read_peer": bool(peer_dir)
        and _read(os.path.join(peer_dir, MARKER)) is not None,
        "can_read_worker_proc": "DATABASE_URL=" in worker_environ,
        "can_list_root_outside": sorted(os.listdir("/")),
        "pid1_cmdline": (_read("/proc/1/cmdline") or "").replace("\0", " ").strip(),
        "tmp": tmp,
        # [soft, hard], -1 for unlimited
        "rlimits": {
            "as": _limit("RLIMIT_AS"),
            "cpu": _limit("RLIMIT_CPU"),
            "fsize": _limit("RLIMIT_FSIZE"),
        },
    }
