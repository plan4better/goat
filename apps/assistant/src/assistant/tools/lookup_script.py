"""``lookup_script``: the model writes Python that chains read-only look-ups.

A chain of reads (search, read the record, check its fields) costs a model
round per step, and each result passes through the conversation. A script
runs the chain in one call and returns only what it prints. It runs in nsjail
without network (``assistant.lookup_sandbox``) and can call only GOAT's read
tools; each call goes through ``execute``, so it carries the user's sign-in,
the permission checks and an audit row like a direct call. Writes stay normal
tool calls: they need cards for consent, undo records and per-call checks.
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai.exceptions import ToolFailed

from assistant.lookup_sandbox import (
    MAX_CALLS,
    CallRefused,
    Spawn,
    jail_spawn,
    run_script,
)
from assistant.tools.catalog import (
    CATALOG_SURFACES,
    FIND_REGION,
    GET_RECORD,
    SEARCH,
)
from assistant.tools.core import FIND, FIND_LAYERS
from assistant.tools.project import (
    COUNT_FEATURES,
    FIELD_STATISTICS,
    GET_FIELDS,
    GET_LAYERS,
    GET_WORKFLOWS,
    GROUP_STATISTICS,
    PROJECT_SURFACES,
    QUERY,
    SAMPLE_FEATURES,
)
from assistant.tools.runtime import (
    InputInvalid,
    ToolEnv,
    ToolSpec,
    execute,
)

MAX_CODE_CHARS = 6_000
#: What the result's ``output`` holds; the rest is cut with a note.
MAX_OUTPUT_CHARS = 8_000
_CUT_NOTE = "\n[Output cut at {n} characters: print less.]"

#: The functions of the script's ``goat`` module and the read tool each calls.
FUNCTIONS: dict[str, ToolSpec[Any, Any]] = {
    "catalog_search": SEARCH,
    "catalog_record": GET_RECORD,
    "find_region": FIND_REGION,
    "core_find": FIND,
    "core_find_layers": FIND_LAYERS,
    "layers": GET_LAYERS,
    "fields": GET_FIELDS,
    "count": COUNT_FEATURES,
    "sample": SAMPLE_FEATURES,
    "field_stats": FIELD_STATISTICS,
    "group_stats": GROUP_STATISTICS,
    "query": QUERY,
    "workflows": GET_WORKFLOWS,
}
#: What ``goat.call`` takes: the function names above and the tools' wire names.
CALLABLE: dict[str, ToolSpec[Any, Any]] = {
    **FUNCTIONS,
    **{spec.wire_name: spec for spec in FUNCTIONS.values()},
}


class LookupScriptInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(
        min_length=1,
        max_length=MAX_CODE_CHARS,
        description="Python 3. Use print() for what you need back.",
    )


class LookupCall(BaseModel):
    name: str
    ok: bool
    ms: int


class LookupScriptResult(BaseModel):
    output: str
    calls: list[LookupCall]
    error: str | None = None


async def _handle(env: ToolEnv, name: str, args: dict[str, Any]) -> Any:
    """One call of the script, through ``execute`` like a direct call."""
    spec = CALLABLE.get(name)
    if spec is None:
        raise CallRefused(
            f"{name!r} is not a look-up the script may call. Allowed: "
            + ", ".join(FUNCTIONS)
        )
    if env.page.surface not in spec.surfaces:
        raise CallRefused(f"{spec.wire_name} is not available on this page.")
    try:
        return await execute(spec, env, args)
    except (InputInvalid, ToolFailed) as exc:
        raise CallRefused(getattr(exc, "message", None) or str(exc)) from exc


async def run_lookup(
    env: ToolEnv, code: str, *, spawn: Spawn | None = None
) -> LookupScriptResult:
    """Runs ``code``. ``spawn`` replaces the jail where a test needs it."""
    config = env.services.sandbox
    if spawn is None:
        if config is None:
            raise ToolFailed("The lookup script is not available here.")
        spawn = jail_spawn(config, tuple(FUNCTIONS))

    async def handle(name: str, args: dict[str, Any]) -> Any:
        return await _handle(env, name, args)

    run = await run_script(code, handle, spawn, max_calls=MAX_CALLS)
    if run.sandbox_failed:
        raise ToolFailed(
            "The lookup script could not run. Use the individual tools instead."
        )
    output = run.output
    if len(output) > MAX_OUTPUT_CHARS:
        output = output[:MAX_OUTPUT_CHARS] + _CUT_NOTE.format(n=MAX_OUTPUT_CHARS)
    return LookupScriptResult(
        output=output,
        calls=[LookupCall(name=c.name, ok=c.ok, ms=c.ms) for c in run.calls],
        error=run.error,
    )


async def _run(env: ToolEnv, args: LookupScriptInput) -> LookupScriptResult:
    return await run_lookup(env, args.code)


LOOKUP_SCRIPT: ToolSpec[LookupScriptInput, LookupScriptResult] = ToolSpec(
    name="lookup.script",
    description=(
        "Run a short Python script of read-only look-ups; only what it prints "
        "comes back. Use it for several dependent look-ups (search, read the "
        "record, check fields) or to filter big results before they reach the "
        "conversation. In the script, goat.NAME(**arguments) calls the tool: "
        "catalog_search, catalog_record (catalog_get_record), find_region "
        "(catalog_find_region), core_find, core_find_layers, layers "
        "(project_get_layers), fields (project_get_fields), count "
        "(project_count_features), sample (project_sample_features), "
        "field_stats (project_field_statistics), group_stats "
        "(project_group_statistics), workflows (project_get_workflows), query "
        "(one read-only DuckDB SELECT over up to five layers by alias: "
        "goat.query(sql='SELECT bezirk, SUM(einwohner) FROM p GROUP BY 1', "
        "layers={'p': 12}) gives columns and rows; sums, counts and shares by "
        "group in one call). "
        "Results are dicts and lists; goat.ToolError is raised when a call is "
        "refused. At most 30 calls and 25 s; no network, no files, no writes."
    ),
    input_model=LookupScriptInput,
    output_model=LookupScriptResult,
    run=_run,
    surfaces=PROJECT_SURFACES | CATALOG_SURFACES,
    only_with_sandbox=True,
)
