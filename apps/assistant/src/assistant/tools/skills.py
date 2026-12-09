"""``skills_load`` (spec §6.1): a built-in skill's instructions, or one of its
reference files. The core pack: offered on every page.

The result stays whole in the conversation's history (``history.KEPT_TOOLS``),
so a skill loaded once is still there in later answers. A model still asks for
it again (a skill's text is about 10,000 tokens, and one answer has asked for it
eight times), so a load of what the model's messages hold already (this
answer's, or an earlier answer's as it is sent back) returns a short note
instead of the text. The check reads the messages the model has
(``ToolEnv.history``), not the stored rows: an answer that was cancelled or
failed keeps no skill text in the model's history, and a load after it brings
the text again.
"""

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai.messages import ModelMessage, ToolReturnPart

from assistant.skills import BUILT_IN, Skill
from assistant.surfaces import SURFACES
from assistant.tools.runtime import InputInvalid, ToolEnv, ToolSpec


class SkillsLoadInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        min_length=1,
        max_length=64,
        description="The skill's name, as the skills list in your instructions gives it.",
    )
    file: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
        description=(
            "A reference file the skill's instructions name, e.g. heatmap.md; "
            "leave it out for the instructions."
        ),
    )


class LoadedSkill(BaseModel):
    name: str
    #: The reference file returned; None for the instructions.
    file: str | None = None
    text: str
    #: With the instructions: the reference files the skill has.
    files: list[str] | None = None
    #: True (else left out) when ``text`` is only a note that the model has the text already.
    already_loaded: bool | None = None


def already_loaded_note(name: str, file: str | None) -> str:
    what = f"{name}/{file}" if file else name
    return (
        f"{what} is already loaded in this conversation; follow the "
        "instructions above, do not load it again."
    )


def in_history(messages: Sequence[ModelMessage], name: str, file: str | None) -> bool:
    """Whether the messages hold the whole text of a skill (``file`` None: its
    instructions, else that reference file) as the model gets them
    (``ctx.messages`` is the processed history, in which a skill result stays
    whole), and not a note, a shortened result or a failure."""
    for message in messages:
        for part in getattr(message, "parts", ()):
            content = part.content if isinstance(part, ToolReturnPart) else None
            if (
                isinstance(part, ToolReturnPart)
                and part.tool_name == SKILLS_LOAD.wire_name
                and isinstance(content, dict)
                and content.get("name") == name
                and content.get("file") == file
                and not content.get("already_loaded")
                and not content.get("shortened")
                and content.get("text")
            ):
                return True
    return False


def load_from(
    skills: Mapping[str, Skill],
) -> Callable[[ToolEnv, SkillsLoadInput], Awaitable[LoadedSkill]]:
    async def run(env: ToolEnv, args: SkillsLoadInput) -> LoadedSkill:
        skill = skills.get(args.name)
        if skill is None:
            listed = ", ".join(sorted(skills)) or "none"
            raise InputInvalid(f"There is no skill {args.name!r}. Skills: {listed}.")
        again = (skill.name, args.file) in env.skills_loaded_now or (
            env.history is not None and in_history(env.history, skill.name, args.file)
        )
        if again:
            if args.file is None and env.skills is not None:
                env.skills.add(skill.name)
            return LoadedSkill(
                name=skill.name,
                file=args.file,
                text=already_loaded_note(skill.name, args.file),
                already_loaded=True,
            )
        if args.file is None:
            env.skills_loaded_now.add((skill.name, None))
            if env.skills is not None:
                env.skills.add(skill.name)
            return LoadedSkill(
                name=skill.name,
                text=skill.instructions,
                files=sorted(skill.files) or None,
            )
        text = skill.files.get(args.file)
        if text is None:
            listed = ", ".join(sorted(skill.files)) or "none"
            raise InputInvalid(
                f"The skill {skill.name!r} has no file {args.file!r}. Its files: {listed}."
            )
        env.skills_loaded_now.add((skill.name, args.file))
        return LoadedSkill(name=skill.name, file=args.file, text=text)

    return run


SKILLS_LOAD: ToolSpec[SkillsLoadInput, LoadedSkill] = ToolSpec(
    name="skills.load",
    description=(
        "Load a skill from the skills list in your instructions: its instructions, "
        "or one of its reference files (file). A skill loaded earlier in this "
        "conversation is still in it; do not load it again."
    ),
    input_model=SkillsLoadInput,
    output_model=LoadedSkill,
    run=load_from(BUILT_IN),
    surfaces=frozenset(SURFACES),
    reruns=True,
)


def loaded_skills(messages: Sequence[Mapping[str, Any]]) -> set[str]:
    """The skills whose instructions an answer of the conversation loaded,
    from ``Repository.list_messages`` rows: a ``skills_load`` part that
    returned without a reference file."""
    loaded: set[str] = set()
    for message in messages:
        if message.get("role") != "assistant":
            continue
        for part in message.get("parts") or []:
            if not isinstance(part, dict) or part.get("type") != "tool":
                continue
            output = part.get("output")
            if (
                part.get("tool_name") == SKILLS_LOAD.wire_name
                and part.get("state") == "output"
                and isinstance(output, dict)
                and isinstance(output.get("name"), str)
                and output.get("file") is None
            ):
                loaded.add(output["name"])
    return loaded
