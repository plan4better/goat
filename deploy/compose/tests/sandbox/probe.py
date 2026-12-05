# py311
"""What a job on the tools worker can see of the worker and of other jobs.

sandbox-check.sh deploys this as f/goat/sandbox_probe and runs it twice: the
first run leaves a marker in a directory of its own under /tmp, outside its
job directory, and returns that directory as ``tmp``; the second gets it as
``peer_dir`` and reports whether the marker is still there. Given ``ca_url``,
it also fetches that address with the TLS context goatlib's saved connections
use (the system CAs plus ``GOAT_CA_BUNDLE``). Given ``redeem_url``, it
posts there with the job's own Windmill token, as a job redeems its grant,
and reports the answer's status; given ``sleep_seconds``, it waits that long
first, which keeps its worker busy. Standard library at the top level, so
Windmill's dependency job has nothing to install.
"""

import os
import resource
import tempfile
import time

MARKER = "marker"


def _read(path: str) -> str | None:
    try:
        with open(path, "rb") as f:
            return f.read().decode(errors="replace")
    except OSError:
        return None


def _limit(name: str) -> list[int]:
    return list(resource.getrlimit(getattr(resource, name)))


def _fstype(mountpoint: str) -> str:
    fstype = ""
    for line in (_read("/proc/self/mounts") or "").splitlines():
        fields = line.split()
        if len(fields) > 2 and fields[1] == mountpoint:
            fstype = fields[2]  # the last mount on a path is the one in use
    return fstype


def _ca_fetch(url: str) -> str:
    """ "ok" when the TLS handshake with ``url`` verifies, whatever the HTTP
    status; otherwise the error."""
    import urllib.error
    import urllib.request

    from goatlib.connections.fetch import _ssl_context

    try:
        urllib.request.urlopen(url, timeout=20, context=_ssl_context()).close()
    except urllib.error.HTTPError:
        pass
    except Exception as e:  # noqa: BLE001 - reported to the check
        return repr(e)
    return "ok"


def _redeem_status(url: str) -> int:
    """The HTTP status processes answers a redemption with this job's token."""
    import urllib.error
    import urllib.request

    request = urllib.request.Request(
        url,
        method="POST",
        headers={"Authorization": f"Bearer {os.environ.get('WM_TOKEN', '')}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.status
    except urllib.error.HTTPError as e:
        return e.code


def main(
    peer_dir: str = "",
    ca_url: str = "",
    redeem_url: str = "",
    sleep_seconds: int = 0,
) -> dict:
    if sleep_seconds:
        time.sleep(sleep_seconds)
    tmp = tempfile.mkdtemp(prefix="goat-probe-", dir="/tmp")
    with open(os.path.join(tmp, MARKER), "w") as f:
        f.write("left by an earlier job")

    # The worker's own environment holds its Windmill database URL, which is
    # never whitelisted: a job that finds it in any process it can see reads
    # the worker's.
    ca_bundle = os.environ.get("GOAT_CA_BUNDLE", "")
    environs = [
        _read(f"/proc/{pid}/environ") or ""
        for pid in os.listdir("/proc")
        if pid.isdigit()
    ]
    return {
        "env_names": sorted(os.environ),
        "can_read_peer": bool(peer_dir)
        and _read(os.path.join(peer_dir, MARKER)) is not None,
        "can_read_worker_proc": any("DATABASE_URL=" in e for e in environs),
        "can_list_root_outside": sorted(os.listdir("/")),
        "app_entries": sorted(os.listdir("/app")) if os.path.isdir("/app") else [],
        # The Windmill API token, which the bundle keeps off the data volume.
        "can_read_windmill_token": _read("/app/data/windmill/.token") is not None,
        "tmp_fstype": _fstype("/tmp"),
        # The CA bundle and what else of its folder the job sees
        "can_read_ca_bundle": bool(ca_bundle) and _read(ca_bundle) is not None,
        "ca_dir_entries": sorted(os.listdir(os.path.dirname(ca_bundle)))
        if ca_bundle and os.path.isdir(os.path.dirname(ca_bundle))
        else [],
        "ca_fetch": _ca_fetch(ca_url) if ca_url else "",
        "redeem_status": _redeem_status(redeem_url) if redeem_url else None,
        "pid1_cmdline": (_read("/proc/1/cmdline") or "").replace("\0", " ").strip(),
        "tmp": tmp,
        # [soft, hard], -1 for unlimited
        "rlimits": {
            "as": _limit("RLIMIT_AS"),
            "cpu": _limit("RLIMIT_CPU"),
            "fsize": _limit("RLIMIT_FSIZE"),
        },
    }
