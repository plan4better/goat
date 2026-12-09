"""Registry invariants and the Pydantic AI adapter (spec §7.1, §7.3, §8.1, §8.3)."""

import re
from collections.abc import Iterable
from typing import Any

from pydantic_ai.messages import RetryPromptPart, ToolReturnPart

from assistant.agent import INSTRUCTIONS, RunDeps, build_agent
from assistant.context import parse_context
from assistant.prompt import SKILLS_INDEX, render_note
from assistant.surfaces import SURFACES
from assistant.tools.registry import (
    ALL_TOOLS,
    BY_WIRE_NAME,
    MCP_TOOLS,
    offered_tools,
    tools_for,
)
from assistant.tools.runtime import ToolSpec
from assistant.tools.testing import (
    RecordingTransport,
    ScriptedModel,
    fake_clients,
    tool_env,
)
from assistant.tools.toolset import REPEATED_CALL
from assistant.user_docs import DOCS_INDEX

_URLISH = {"url", "href", "uri", "link", "endpoint", "host"}


def _walk(schema: Any) -> list[tuple[str, dict[str, Any]]]:
    found: list[tuple[str, dict[str, Any]]] = []
    if isinstance(schema, dict):
        for name, sub in (schema.get("properties") or {}).items():
            found.append((name, sub))
        for value in schema.values():
            found.extend(_walk(value))
    elif isinstance(schema, list):
        for value in schema:
            found.extend(_walk(value))
    return found


def test_names_are_unique_namespaced_and_sorted() -> None:
    names = [spec.wire_name for spec in ALL_TOOLS]
    assert names == sorted(names) and len(set(names)) == len(names)
    for spec in ALL_TOOLS:
        assert re.fullmatch(
            r"(core|catalog|project|map|style|ask|skills|docs|document|workflow|undo|lookup)\.[a-z_]+",
            spec.name,
        )
        assert re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", spec.wire_name)
        assert BY_WIRE_NAME[spec.wire_name] is spec
        assert len(spec.description) >= 20


def test_every_argument_is_described() -> None:
    for spec in ALL_TOOLS:
        for name, sub in spec.json_schema().get("properties", {}).items():
            assert "description" in sub, f"{spec.wire_name}.{name}"


def test_packs_per_surface_follow_the_spec() -> None:
    def names(surface: str) -> set[str]:
        return {spec.wire_name for spec in tools_for(surface)}  # type: ignore[arg-type]

    core = {
        "ask_user",
        "core_find",
        "core_find_layers",
        "core_page_context",
        "core_show_items",
        "core_whoami",
        "docs_read",
        "document_read",
        "skills_load",
    }
    catalog_read = {
        "catalog_describe",
        "catalog_find_region",
        "catalog_get_record",
        "catalog_search",
        "catalog_show_records",
        "catalog_suggest_terms",
    }
    project_read = {
        "project_area_statistics",
        "project_count_features",
        "project_field_statistics",
        "project_get_fields",
        "project_get_layers",
        "project_get_layouts",
        "project_get_workflows",
        "project_group_statistics",
        "project_sample_features",
    }
    # The public catalog is searchable from every page, and a filter suggestion
    # is offered everywhere: off the catalog page its card opens the catalog.
    catalog = catalog_read | {"catalog_propose_filters"}
    # Spec 2026-10-17 §3: the workflows pack, on the two pages that build workflows.
    workflows = {
        "project_add_catalog_layer",
        "project_add_dataset",
        "workflow_check_draft",
        "workflow_create",
        "workflow_create_from_template",
        "workflow_describe_tool",
        "workflow_find_templates",
        "workflow_get",
        "workflow_last_run",
        "workflow_run",
        "workflow_tools",
        "workflow_update",
    }
    # The pages whose answers' changes the dock's undo takes back take them
    # back on a typed request too.
    undo = {"undo_changes"}
    # Decision T16: Home reads other projects (with an explicit project_id).
    # Only the map page changes the map and reads, looks up and changes styles,
    # and creates layers from rows. The address search (where a geocoder is set
    # up) is on Home and the project pages.
    address = {"map_find_address"}
    # The lookup script (where the sandbox is set up) is on every page.
    lookup = {"lookup_script"}
    # Loading OpenStreetMap, Overture and the public transport network (with
    # the skill load-data) on the pages that build on data.
    fetch = {"project_fetch_features", "project_fetch_pt_network"}
    expected = {
        "catalog": core | catalog | lookup,
        "none": core | catalog | project_read | address | lookup,
        "project.map": core
        | catalog
        | project_read
        | {"map_update", "map_screenshot", "style_catalog", "style_get", "style_update"}
        | {"project_create_layer"}
        | workflows
        | undo
        | address
        | lookup
        | fetch,
        "project.workflows": core
        | catalog
        | project_read
        | workflows
        | undo
        | fetch
        | address
        | lookup,
        "project.layouts": core | catalog | project_read | address | lookup,
        "project.dashboard": core | catalog | project_read | address | lookup,
    }
    assert set(expected) == set(SURFACES)
    for surface, wire_names in expected.items():
        assert names(surface) == wire_names, surface
    for surface in SURFACES:
        # The spec's target is 10-20 per page (§7.3). Every request carries
        # the definitions of the tools it offers, so a tool only some answers
        # need comes with a skill (``SKILL_TOOLS``) and the cap counts what a
        # request offers before any skill is loaded: 40 (Elias, 09.12.2026).
        # Every tool of a page together stays at 48 on the map and 42
        # elsewhere. Raising either is a decision, not a fix. A tool offered
        # only in a conversation with attached files (document_read) or where
        # nsjail is set up (the lookup script) costs the others nothing.
        def counted(specs: Iterable[ToolSpec[Any, Any]]) -> list[str]:
            return [
                s.wire_name
                for s in specs
                if not s.only_with_documents and not s.only_with_sandbox
            ]

        assert len(counted(offered_tools(surface, set()))) <= 40, surface
        assert len(counted(tools_for(surface))) <= (
            48 if surface == "project.map" else 42
        ), surface
        assert [s.wire_name for s in tools_for(surface)] == sorted(
            s.wire_name for s in tools_for(surface)
        )


def test_mcp_publishes_the_five_read_only_catalog_tools() -> None:
    assert {spec.wire_name for spec in MCP_TOOLS} == {
        "catalog_search",
        "catalog_describe",
        "catalog_get_record",
        "catalog_suggest_terms",
        "catalog_find_region",
    }
    assert all(spec.risk == "read" for spec in MCP_TOOLS)


#: The write tools (spec 2026-10-17 §3): they create, run a workflow or change
#: one, change a layer's style or the map, or take an answer's changes back;
#: none deletes what exists, beyond a step removed in a workflow edit, a part
#: removed in a style edit, an empty group removed from the map and a style an
#: answer created that its undo removes.
WRITE_TOOLS = {
    "map_update",
    "project_add_catalog_layer",
    "project_add_dataset",
    "project_create_layer",
    "project_fetch_features",
    "project_fetch_pt_network",
    "style_update",
    "undo_changes",
    "workflow_create",
    "workflow_create_from_template",
    "workflow_run",
    "workflow_update",
}


def test_risk_classes() -> None:
    for spec in ALL_TOOLS:
        if spec.wire_name in WRITE_TOOLS:
            assert (spec.risk, spec.scope) == ("write", "goat:write"), spec.wire_name
        else:
            assert spec.risk == ("propose" if "propose" in spec.name else "read")
            assert spec.scope == "goat:read"


def test_the_typed_undo_takes_no_id_from_the_model() -> None:
    """Which answer goes back follows from the conversation; the one argument
    is a card value the tool itself named."""
    schema = BY_WIRE_NAME["undo_changes"].json_schema()
    assert set(schema["properties"]) == {"confirm"}
    assert schema.get("required", []) == []


def test_write_tools_take_no_project_id() -> None:
    """The project a write goes into is the page's: no argument can name another."""
    writes = [spec for spec in ALL_TOOLS if spec.risk == "write"]
    assert {spec.wire_name for spec in writes} == WRITE_TOOLS
    for spec in writes:
        names = {name for name, _ in _walk(spec.json_schema())}
        assert "project_id" not in names, spec.wire_name


def test_what_a_write_makes_stale_are_tools_whose_results_repeat() -> None:
    """A name in ``ToolSpec.invalidates`` that names no tool, or one whose
    repeated call runs again anyway, would silently keep a stale result: the
    reads of a workflow, and its run, whose repeat in an answer returns the
    earlier summary (``ToolSpec.repeatable``); the reads of a style and of the
    layers with their styles."""
    named = {name for spec in ALL_TOOLS for name in spec.invalidates}
    assert named == {
        "workflow_get",
        "project_get_workflows",
        "workflow_run",
        "workflow_last_run",
        "style_get",
        "project_get_layers",
        # The filtered reads, which can count under the saved filters.
        "project_count_features",
        "project_field_statistics",
        "project_group_statistics",
        "project_area_statistics",
        "project_sample_features",
        # A landed edit also forgets the earlier edits of what it changed.
        "workflow_update",
        "style_update",
        "map_update",
    }
    for name in named:
        spec = BY_WIRE_NAME[name]
        assert spec.risk == "read" or spec.repeatable is not None, name


#: The largest count a pattern in a tool's schema may repeat up to. A provider
#: that enforces tool schemas strictly (melious on Requesty) rejected the tool
#: list as malformed with a ``{1,300}`` in it; longer limits go in max_length.
_MAX_PATTERN_COUNT = 64


def test_patterns_keep_long_limits_out_of_the_pattern() -> None:
    for spec in ALL_TOOLS:
        for name, sub in _walk(spec.json_schema()):
            for upper in re.findall(r"\{\d*,(\d+)\}", sub.get("pattern", "")):
                assert int(upper) <= _MAX_PATTERN_COUNT, f"{spec.wire_name}.{name}"


def test_record_ids_keep_their_length_limit() -> None:
    from assistant.context import is_record_id

    assert is_record_id("de-bkg-vg250") and is_record_id("a" * 300)
    assert not is_record_id("a" * 301)
    assert not is_record_id("") and not is_record_id("a/b")


def test_no_tool_can_send_data_out() -> None:
    """Spec §8.3: no tool takes a URL, so none can fetch or send anywhere."""
    for spec in ALL_TOOLS:
        for name, sub in _walk(spec.json_schema()):
            assert name.lower() not in _URLISH, f"{spec.wire_name}.{name}"
            assert sub.get("format") not in ("uri", "url"), f"{spec.wire_name}.{name}"


def test_no_tool_takes_a_layer_uuid() -> None:
    """Review Focus 1: layers are named by (project_id, layer_project_id) only."""
    for spec in ALL_TOOLS:
        assert "layer_id" not in {
            name for name, _ in _walk(spec.json_schema())
        }, spec.wire_name


def _deps(page: Any, transport: Any = None) -> RunDeps:
    async def emit(event: Any) -> None:
        return None

    return RunDeps(
        message_id="m1",
        emit=emit,
        env=tool_env(fake_clients(catalog=transport), page=page),
        prompt_note=render_note(page, None, "de"),
    )


async def test_the_model_sees_fixed_instructions_the_tools_in_order_and_the_note_in_the_message() -> (
    None
):
    from assistant.prompt import with_note

    script = ScriptedModel()
    agent = build_agent(script.model)
    page = parse_context({"surface": "catalog", "q": "rad"})
    deps = _deps(page)
    await agent.run(with_note(deps.prompt_note, "hi"), deps=deps)
    await agent.run(with_note(deps.prompt_note, "hi again"), deps=deps)
    first, second = script.infos
    names = [tool.name for tool in first.function_tools]
    # Without attached files, document_read is not offered (only_with_documents).
    assert names == [
        spec.wire_name
        for spec in tools_for("catalog")
        if not spec.only_with_documents and not spec.only_with_sandbox
    ]
    assert names == [tool.name for tool in second.function_tools]
    # Only the fixed instructions, identical in every request: the cached prefix.
    for info in (first, second):
        parts = info.model_request_parameters.instruction_parts or []
        # The skills index and the docs list follow the instructions in the
        # same cached part.
        assert [(p.content, p.dynamic) for p in parts] == [
            (f"{INSTRUCTIONS}\n\n{SKILLS_INDEX}\n\n{DOCS_INDEX}", False)
        ]
    # The note leads the user message.
    note = script.note(0)
    assert note.startswith("<goat-note>\nInterface language: German")
    assert "Answer in the language of the user's newest message" in INSTRUCTIONS


def test_the_instructions_and_page_notes_name_only_tools_that_exist() -> None:
    """A renamed or removed tool must not linger in the prompt: a model told to
    call a tool it doesn't have improvises with the others."""
    from assistant.prompt import (
        _DOCUMENT_LIMITS,
        _MAP_STYLES,
        _NO_PROJECT,
        _OPEN_PROJECT,
        _WORKFLOWS_PAGE_LIMITS,
        MAP_WORKFLOWS,
    )

    text = " ".join(
        (
            INSTRUCTIONS,
            _DOCUMENT_LIMITS,
            _WORKFLOWS_PAGE_LIMITS,
            _MAP_STYLES,
            MAP_WORKFLOWS,
            _NO_PROJECT,
            _OPEN_PROJECT,
        )
    )
    # project_id is an argument, not a tool.
    named = set(
        re.findall(
            r"\b(?:catalog|core|project|workflow|map|style|ask|skills|undo)_[a-z_]+\b",
            text,
        )
    ) - {"project_id"}
    assert named, "the prompt names tools"
    assert named <= set(BY_WIRE_NAME), named - set(BY_WIRE_NAME)


async def test_without_a_tool_env_no_goat_tools_are_offered() -> None:
    script = ScriptedModel()

    async def emit(event: Any) -> None:
        return None

    await build_agent(script.model).run("hi", deps=RunDeps(message_id="m1", emit=emit))
    assert script.infos[0].function_tools == []


async def test_invalid_arguments_go_back_to_the_model(
    catalog_transport: RecordingTransport,
) -> None:
    script = ScriptedModel([("catalog_suggest_terms", {})])
    await build_agent(script.model).run(
        "hi", deps=_deps(parse_context({"surface": "catalog"}), catalog_transport)
    )
    retry = [
        part
        for message in script.requests[1]
        for part in getattr(message, "parts", [])
        if isinstance(part, RetryPromptPart)
    ]
    assert retry and "prefix" in str(retry[0].content)
    assert catalog_transport.requests == []


async def test_repeated_invalid_arguments_fail_the_call_not_the_run(
    catalog_transport: RecordingTransport,
) -> None:
    """Decision T22: after the last retry the call fails and the model goes on."""
    script = ScriptedModel(
        [("catalog_suggest_terms", {})] * 4, answer="I could not check that word."
    )
    result = await build_agent(script.model).run(
        "hi", deps=_deps(parse_context({"surface": "catalog"}), catalog_transport)
    )
    assert result.output == "I could not check that word."
    last_request = script.requests[-1]
    texts = [
        str(getattr(part, "content", ""))
        for message in last_request
        for part in getattr(message, "parts", [])
    ]
    assert any("Gave up after 4 invalid calls" in text for text in texts)
    assert catalog_transport.requests == []


async def test_a_tool_call_runs_through_execute(
    catalog_transport: RecordingTransport,
) -> None:
    script = ScriptedModel([("catalog_suggest_terms", {"prefix": "radver"})])
    await build_agent(script.model).run(
        "hi", deps=_deps(parse_context({"surface": "catalog"}), catalog_transport)
    )
    assert [r.url.path for r in catalog_transport.requests] == ["/stac/suggest"]


async def test_an_argument_named_ctx_reaches_execute(
    catalog_transport: RecordingTransport,
) -> None:
    script = ScriptedModel([("catalog_suggest_terms", {"ctx": 1, "prefix": "rad"})])
    result = await build_agent(script.model).run(
        "hi", deps=_deps(parse_context({"surface": "catalog"}), catalog_transport)
    )
    assert result.output == "done"
    retry = _retries(script)
    assert retry and "ctx" in str(retry[0].content)
    assert catalog_transport.requests == []


async def test_a_tool_of_another_surface_does_not_end_the_run(
    catalog_transport: RecordingTransport,
) -> None:
    """History from another page can name tools this page does not offer,
    and an older conversation a tool that no longer exists."""
    script = ScriptedModel([("map_propose_view", {})] * 2, answer="ok")
    result = await build_agent(script.model).run(
        "hi", deps=_deps(parse_context({"surface": "catalog"}), catalog_transport)
    )
    assert result.output == "ok"


async def test_arguments_that_are_not_an_object_go_back_to_the_model(
    catalog_transport: RecordingTransport,
) -> None:
    script = ScriptedModel([("catalog_suggest_terms", "[1, 2]")], answer="fixed")
    result = await build_agent(script.model).run(
        "hi", deps=_deps(parse_context({"surface": "catalog"}), catalog_transport)
    )
    assert result.output == "fixed"
    retry = _retries(script)
    assert retry and "JSON object" in str(retry[0].content)
    assert catalog_transport.requests == []


async def test_a_repeated_read_call_gets_the_earlier_result(
    catalog_transport: RecordingTransport,
) -> None:
    """The same question again, defaults spelled out or not, is answered from
    the first call: one request, and the model is told it repeated itself."""
    script = ScriptedModel(
        [
            ("catalog_suggest_terms", {"prefix": "radver"}),
            ("catalog_suggest_terms", {"prefix": "radver", "limit": 10}),
            ("catalog_suggest_terms", {"prefix": "radver", "limit": 3}),
        ]
    )
    deps = _deps(parse_context({"surface": "catalog"}), catalog_transport)
    await build_agent(script.model).run("hi", deps=deps)
    assert [r.url.path for r in catalog_transport.requests] == ["/stac/suggest"] * 2
    first, repeated, other = [
        part.content
        for message in script.requests[-1]
        for part in getattr(message, "parts", [])
        if isinstance(part, ToolReturnPart)
    ]
    assert repeated == {**first, "repeated_call": REPEATED_CALL}
    assert "repeated_call" not in first and "repeated_call" not in other


def test_proposals_and_cards_are_never_answered_from_an_earlier_call() -> None:
    from assistant.tools.toolset import _call_key

    shown = BY_WIRE_NAME["core_show_items"]
    proposal = BY_WIRE_NAME["catalog_propose_filters"]
    assert proposal.risk == "propose"
    assert _call_key(proposal, {"title": "Cycling", "q": "cycling"}) is None
    assert (
        _call_key(shown, {"groups": [{"items": [{"kind": "project", "id": "p"}]}]})
        is None
    )
    assert _call_key(BY_WIRE_NAME["catalog_suggest_terms"], {"prefix": 1}) is None


def _retries(script: ScriptedModel) -> list[RetryPromptPart]:
    return [
        part
        for message in script.requests[1]
        for part in getattr(message, "parts", [])
        if isinstance(part, RetryPromptPart)
    ]
