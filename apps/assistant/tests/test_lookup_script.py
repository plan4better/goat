"""``lookup_script``: the stdio protocol and its limits (the jail replaced by
plain ``python3 -I``), the jail's command line, the tool withheld without the
setting, and a run through the real nsjail where it can start."""

import asyncio
import os
import sys
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from pydantic_ai.exceptions import ToolFailed

from assistant import lookup_sandbox as sandbox
from assistant.config import AssistantSettings
from assistant.context import parse_context
from assistant.login import StaticLogin
from assistant.lookup_sandbox import SandboxConfig, jail_command
from assistant.tools import lookup_script as tool
from assistant.tools.http import sandbox_config
from assistant.tools.lookup_script import FUNCTIONS, LOOKUP_SCRIPT, run_lookup
from assistant.tools.registry import offered_tools
from assistant.tools.runtime import ToolEnv, execute
from assistant.tools.testing import Recorder, fake_clients, tool_env

PROJECT = UUID(int=7)
COLLECTIONS = {
    "numberMatched": 1,
    "collections": [{"id": "ds1", "title": "Bike lanes", "description": "x"}],
}
SEARCH_ROUTES: dict[tuple[str, str], Any] = {
    ("GET", "/stac/collections"): COLLECTIONS,
    ("GET", "/stac/aggregate"): {"aggregations": []},
}


def plain_spawn() -> Any:
    """The bootstrap in a plain interpreter: for protocol tests only."""
    program = sandbox.bootstrap(tuple(FUNCTIONS))

    async def spawn() -> asyncio.subprocess.Process:
        return await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            "-c",
            program,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=sandbox.MAX_LINE_BYTES,
        )

    return spawn


def _env(recorder: Recorder | None = None, surface: str = "none") -> ToolEnv:
    return tool_env(
        fake_clients(core=recorder, geoapi=recorder, catalog=recorder),
        login=StaticLogin("user-token"),
        page=parse_context(
            {"surface": surface}
            if surface in ("none", "catalog")
            else {"surface": surface, "project_id": str(PROJECT)}
        ),
    )


async def _run(code: str, recorder: Recorder | None = None, **kw: Any) -> Any:
    return await run_lookup(_env(recorder), code, spawn=plain_spawn(), **kw)


async def test_a_script_searches_reads_a_record_and_prints() -> None:
    recorder = Recorder(
        {
            **SEARCH_ROUTES,
            ("GET", "/stac/resolve/ds1"): {
                "kind": "collection",
                "collection": {"id": "ds1", "title": "Bike lanes"},
                "items": [],
            },
        }
    )
    code = (
        "found = goat.catalog_search(q='rad')\n"
        "first = found['results'][0]['id']\n"
        "record = goat.catalog_record(item_id=first)\n"
        "print(first, record['id'] if 'id' in record else sorted(record))\n"
        "print('end')\n"
    )
    result = await _run(code, recorder)
    assert result.error is None, result.error
    assert result.output.startswith("ds1 ")
    assert result.output.endswith("end\n")
    assert [c.name for c in result.calls] == ["catalog_search", "catalog_record"]
    assert all(c.ok for c in result.calls)


async def test_a_refused_call_raises_tool_error_in_the_script() -> None:
    code = (
        "try:\n"
        "    goat.count()\n"
        "except goat.ToolError as exc:\n"
        "    print('refused:', exc)\n"
    )
    result = await _run(code)
    assert result.error is None
    assert result.output.startswith("refused: ")
    assert result.calls[0].ok is False


async def test_a_call_with_arguments_the_tool_does_not_know_is_refused() -> None:
    code = "goat.catalog_search(nonsense=1)"
    result = await _run(code)
    assert "ToolError" in (result.error or "")
    assert "Invalid arguments" in (result.error or "")


async def test_a_name_outside_the_list_is_refused_and_not_run() -> None:
    code = (
        "try:\n"
        "    goat.call('project_create_layer', name='x')\n"
        "except goat.ToolError as exc:\n"
        "    print(exc)\n"
    )
    recorder = Recorder()
    result = await _run(code, recorder)
    assert "not a look-up the script may call" in result.output
    assert recorder.requests == []
    assert result.calls[0].ok is False


async def test_call_takes_a_wire_name_too() -> None:
    recorder = Recorder(SEARCH_ROUTES)
    result = await _run("goat.call('catalog_search', q='rad'); print('ok')", recorder)
    assert result.error is None
    assert result.output == "ok\n"


async def test_calls_past_the_limit_are_refused() -> None:
    code = (
        "n = 0\n"
        "for _ in range(40):\n"
        "    try:\n"
        "        goat.call('catalog_search', q='x'); n += 1\n"
        "    except goat.ToolError as exc:\n"
        "        print(exc); break\n"
        "print(n)\n"
    )
    recorder = Recorder(SEARCH_ROUTES)
    result = await _run(code, recorder)
    assert "At most 30 calls" in result.output
    assert result.output.rstrip().endswith("30")
    assert len(result.calls) == 30


async def test_a_script_that_keeps_calling_past_the_limit_is_stopped() -> None:
    code = (
        "while True:\n"
        "    try:\n"
        "        goat.call('catalog_search', q='x')\n"
        "    except goat.ToolError:\n"
        "        pass\n"
    )
    recorder = Recorder(SEARCH_ROUTES)
    result = await _run(code, recorder)
    assert "past the limit" in (result.error or "")


async def test_a_script_past_the_clock_is_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sandbox, "TIMEOUT_SECONDS", 1.0)
    run = await sandbox.run_script(
        "import time\ntime.sleep(30)",
        _unused_handle,
        plain_spawn(),
        timeout=1.0,
    )
    assert "longer than 1 s" in (run.error or "")
    assert run.sandbox_failed is False


async def _unused_handle(name: str, args: dict[str, Any]) -> Any:
    raise AssertionError("no call expected")


async def test_a_syntax_error_comes_back_short() -> None:
    result = await _run("def broken(:\n    pass")
    assert "SyntaxError" in (result.error or "")
    assert len(result.error or "") < 400
    assert "bootstrap" not in (result.error or "")


async def test_a_runtime_error_shows_only_the_scripts_frames() -> None:
    result = await _run("x = 1\nprint(1 / 0)")
    assert "ZeroDivisionError" in (result.error or "")
    assert 'File "<script>", line 2' in (result.error or "")
    assert result.output == ""


async def test_output_is_capped_with_a_note() -> None:
    result = await _run("print('x' * 20000)")
    assert result.output.startswith("xxxx")
    assert len(result.output) < tool.MAX_OUTPUT_CHARS + 100
    assert "Output cut" in result.output


async def test_a_script_cannot_fill_the_service_with_output() -> None:
    result = await _run("for _ in range(200):\n    print('y' * 10000)")
    assert result.error is None
    assert len(result.output) <= tool.MAX_OUTPUT_CHARS + 100


async def test_native_writes_to_stdout_do_not_break_the_protocol() -> None:
    result = await _run("import os\nos.write(1, b'garbage\\n')\nprint('fine')")
    assert result.error is None
    assert result.output == "fine\n"


async def test_a_child_speaking_out_of_protocol_ends_the_run() -> None:
    async def spawn() -> asyncio.subprocess.Process:
        return await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            "-c",
            "import sys; sys.stdin.readline(); print('not json'); sys.stdout.flush()",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

    with pytest.raises(ToolFailed, match="could not run"):
        await run_lookup(_env(), "print(1)", spawn=spawn)


def _ending(status: int) -> Any:
    """A child that reads nothing and exits with ``status`` at once."""

    async def spawn() -> asyncio.subprocess.Process:
        return await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            "-c",
            f"raise SystemExit({status})",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

    return spawn


async def test_a_script_that_ends_without_a_result_is_the_scripts_error() -> None:
    """A script that exits, or that a CPU, memory or process limit kills,
    is the script's doing: the model reads why, the sandbox is not blamed."""
    result = await run_lookup(_env(), "print(1)", spawn=_ending(0))
    assert result.error is not None and "ended without its result" in result.error
    killed = await run_lookup(_env(), "print(1)", spawn=_ending(137))
    assert killed.error is not None and "a limit" in killed.error


async def test_a_jail_that_could_not_be_set_up_fails_the_tool() -> None:
    with pytest.raises(ToolFailed, match="could not run"):
        await run_lookup(_env(), "print(1)", spawn=_ending(sandbox.JAIL_SETUP_FAILED))


async def test_an_oversized_line_ends_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    async def spawn() -> asyncio.subprocess.Process:
        return await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            "-c",
            "import sys; sys.stdin.readline(); print('x' * 5000)",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=1000,
        )

    with pytest.raises(ToolFailed):
        await run_lookup(_env(), "print(1)", spawn=spawn)


async def test_the_page_must_offer_the_tool_a_script_calls() -> None:
    code = "try:\n    goat.layers()\nexcept goat.ToolError as exc:\n    print(exc)\n"
    result = await run_lookup(_env(surface="catalog"), code, spawn=plain_spawn())
    assert "not available on this page" in result.output


async def test_the_inner_calls_are_audited_like_direct_ones() -> None:
    rows: list[dict[str, Any]] = []

    class FakeRepo:
        async def insert_tool_call(self, **row: Any) -> None:
            rows.append(row)

    env = _env(Recorder(SEARCH_ROUTES))
    env.repo = FakeRepo()  # type: ignore[assignment]
    env.services.sandbox = SandboxConfig(nsjail="/nonexistent")
    await run_lookup(
        env,
        "goat.catalog_search(q='a')\ngoat.catalog_search(q='b')",
        spawn=plain_spawn(),
    )
    assert [r["tool"] for r in rows] == ["catalog_search", "catalog_search"]
    assert all(r["user_id"] == env.user_id for r in rows)


async def test_a_jail_that_cannot_start_fails_the_tool_and_runs_nothing() -> None:
    env = _env()
    env.services.sandbox = SandboxConfig(nsjail="/nonexistent/nsjail")
    with pytest.raises(ToolFailed, match="could not run"):
        await execute(LOOKUP_SCRIPT, env, {"code": "print(1)"})


async def test_without_the_setting_nothing_runs() -> None:
    with pytest.raises(ToolFailed, match="not available"):
        await execute(LOOKUP_SCRIPT, _env(), {"code": "print(1)"})


async def test_the_code_is_limited_to_about_six_thousand_characters() -> None:
    env = _env()
    with pytest.raises(Exception, match="at most 6000"):
        await execute(LOOKUP_SCRIPT, env, {"code": "#" * 6001})


# -- the command line ----------------------------------------------------------


def test_the_jail_command() -> None:
    config = SandboxConfig(
        nsjail="/usr/local/lib/nsjail-goat/nsjail",
        library_path="/usr/local/lib/nsjail-goat/lib",
        python="/usr/bin/python3",
    )
    command = jail_command(config, "print(1)")
    assert command[0] == "/usr/local/lib/nsjail-goat/nsjail"
    assert command[-4:] == ["/usr/bin/python3", "-I", "-c", "print(1)"]
    assert command[command.index("--") + 1 :][0] == "/usr/bin/python3"
    for flag in ("-Mo", "-q", "--disable_proc"):
        assert flag in command
    assert "--disable_clone_newnet" not in command and "-N" not in command
    assert "-e" not in command and "--keep_env" not in command
    pairs = {command[i]: command[i + 1] for i in range(len(command) - 1)}
    assert pairs["--user"] == pairs["--group"] == "99999"
    assert pairs["--max_cpus"] == "1"
    assert pairs["--time_limit"] == str(sandbox.JAIL_TIME_LIMIT_SECONDS)
    assert pairs["-D"] == "/tmp"
    assert pairs["-m"] == f"none:/tmp:tmpfs:size={sandbox.TMP_SIZE_BYTES}"
    assert pairs["--rlimit_nproc"] == str(sandbox.RLIMIT_NPROC)
    for rlimit in ("--rlimit_as", "--rlimit_cpu", "--rlimit_fsize", "--rlimit_nofile"):
        assert rlimit in pairs
    binds = [command[i + 1] for i, a in enumerate(command) if a == "-R"]
    assert binds == ["/usr", "/lib", "/lib64", "/bin"]
    envs = [command[i + 1] for i, a in enumerate(command) if a == "-E"]
    assert sorted(envs) == ["LANG=C.UTF-8", "PYTHONIOENCODING=utf-8"]
    assert sandbox.jail_environment(config) == {
        "LD_LIBRARY_PATH": "/usr/local/lib/nsjail-goat/lib"
    }
    assert sandbox.jail_environment(SandboxConfig(nsjail="x")) == {}


# -- the setting ---------------------------------------------------------------


def _settings(**values: Any) -> AssistantSettings:
    return AssistantSettings.model_validate(values)


def test_the_sandbox_is_off_without_the_setting(tmp_path: Path) -> None:
    assert sandbox_config(_settings()) is None
    assert sandbox_config(_settings(sandbox_nsjail="  ")) is None
    # A path that is no executable file: not offered either.
    assert sandbox_config(_settings(sandbox_nsjail=str(tmp_path / "missing"))) is None
    binary = tmp_path / "nsjail"
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o755)
    config = sandbox_config(
        _settings(sandbox_nsjail=str(binary), sandbox_library_path="/lib/x")
    )
    assert config == SandboxConfig(str(binary), "/lib/x", "/usr/bin/python3")


def test_the_tool_is_flagged_as_needing_the_sandbox() -> None:
    assert LOOKUP_SCRIPT.only_with_sandbox
    assert "lookup_script" in {s.wire_name for s in offered_tools("none")}


async def test_the_toolset_withholds_the_tool_without_the_sandbox() -> None:
    from types import SimpleNamespace  # noqa: PLC0415

    from pydantic_ai.tools import ToolDefinition  # noqa: PLC0415

    from assistant.tools.registry import ALL_TOOLS  # noqa: PLC0415
    from assistant.tools.toolset import _surface_tools  # noqa: PLC0415

    defs = [
        ToolDefinition(name=s.wire_name, parameters_json_schema={}) for s in ALL_TOOLS
    ]

    async def names(env: ToolEnv) -> set[str]:
        ctx: Any = SimpleNamespace(deps=SimpleNamespace(env=env, asked=False))
        return {d.name for d in await _surface_tools(ctx, list(defs))}

    env = _env()
    assert "lookup_script" not in await names(env)
    env.services.sandbox = SandboxConfig(nsjail="/x")
    assert "lookup_script" in await names(env)


def test_the_description_stays_short() -> None:
    assert len(LOOKUP_SCRIPT.description) < 1_100


# -- the real jail -------------------------------------------------------------

REAL = SandboxConfig(
    nsjail=os.environ.get("TEST_NSJAIL", "/usr/local/lib/nsjail-goat/nsjail"),
    library_path=os.environ.get(
        "TEST_NSJAIL_LIBRARY_PATH", "/usr/local/lib/nsjail-goat/lib"
    ),
)


def _jail_starts() -> bool:
    import subprocess  # noqa: PLC0415

    if not os.access(REAL.nsjail, os.X_OK):
        return False
    try:
        done = subprocess.run(
            jail_command(REAL, "print('jail works')"),
            env=sandbox.jail_environment(REAL),
            capture_output=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0 and b"jail works" in done.stdout


needs_jail = pytest.mark.skipif(
    not _jail_starts(), reason="nsjail is not installed or cannot create a jail here"
)


@needs_jail
async def test_a_script_runs_through_the_real_jail() -> None:
    recorder = Recorder(SEARCH_ROUTES)
    env = _env(recorder)
    env.services.sandbox = REAL
    result = await run_lookup(env, "goat.catalog_search(q='rad')\nprint('through')")
    assert result.error is None, result.error
    assert result.output == "through\n"
    assert [c.name for c in result.calls] == ["catalog_search"]


@needs_jail
async def test_the_jail_has_no_network_and_a_read_only_file_system() -> None:
    env = _env()
    env.services.sandbox = REAL
    code = """
import socket, os
try:
    socket.create_connection(("1.1.1.1", 80), timeout=3)
    print("network: reachable")
except OSError as exc:
    print("network: blocked", type(exc).__name__)
for path in ("/usr/x", "/etc/x", "/home/x", "/x"):
    try:
        open(path, "w").close()
        print(path, "writable")
    except OSError:
        print(path, "read-only")
with open("/tmp/x", "w") as f:
    f.write("ok")
print("/tmp writable")
print("env", sorted(os.environ))
print("uid", os.getuid())
"""
    result = await run_lookup(env, code)
    assert result.error is None, result.error
    assert "network: blocked" in result.output
    assert "writable\n" not in result.output.replace("/tmp writable", "")
    assert "/tmp writable" in result.output
    assert "uid 99999" in result.output
    assert "HOME" not in result.output and "PATH" not in result.output


@needs_jail
async def test_a_fork_bomb_stops_at_the_process_limit() -> None:
    env = _env()
    env.services.sandbox = REAL
    code = """
import os, time
made = 0
for _ in range(40):
    try:
        pid = os.fork()
    except OSError:
        break
    if pid == 0:
        time.sleep(1)
        os._exit(0)
    made += 1
print("forked", made)
"""
    result = await run_lookup(env, code)
    assert result.error is None, result.error
    made = int(result.output.split()[-1])
    assert made < sandbox.RLIMIT_NPROC
