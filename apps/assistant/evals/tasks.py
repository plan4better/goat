"""Eval tasks and the checks that grade them.

Tasks live in one JSON Lines file per suite, one task per line, so a diff shows
one task per changed line. Bump ``EVAL_SET_VERSION`` whenever a task or a check changes
meaning: a model is "tested" for one version of the set.
"""

from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from assistant.surfaces import Locale

EVAL_SET_VERSION = 36

HERE = Path(__file__).resolve().parent
Suite = Literal["catalog", "project", "workflow", "map"]
TASK_FILES: dict[Suite, Path] = {
    "catalog": HERE / "catalog_tasks.jsonl",
    "project": HERE / "project_tasks.jsonl",
    "workflow": HERE / "workflow_tasks.jsonl",
    "map": HERE / "map_tasks.jsonl",
}


class _Check(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Graded(_Check):
    """A check of a task. In a task of several messages (``conversation``) it
    grades the answer to ``prompt`` unless it names another turn."""

    #: The turn graded, counted from 1 over the eval user's messages: the
    #: conversation's, then the prompt's. A turn holds the answer to the
    #: message and the answer after the card the eval user answered in it;
    #: the tools, answer and length checks read that turn, the style and map
    #: checks the project before and after it. "all" grades the whole
    #: conversation: every call, and the project before its first turn and
    #: after its last.
    turn: Annotated[int, Field(ge=1)] | Literal["all"] | None = None


class Oracle(_Check):
    """An expected value computed from the fixed backends at grading time."""

    op: Literal[
        "catalog_count", "count", "sum", "min", "max", "mean", "distinct", "top"
    ]
    #: Fixture project layer (all but catalog_count).
    layer: str | None = None
    field: str | None = None
    #: CQL2-JSON over the layer's features.
    filter: dict[str, Any] | None = None
    #: catalog_count: query parameters of GET /stac/collections.
    params: dict[str, Any] = Field(default_factory=dict)


class RecordsCheck(_Graded):
    """The run's catalog tool results contain these records (an item or its dataset)."""

    kind: Literal["records"]
    include: list[str] = Field(min_length=1)
    exclude: list[str] = Field(default_factory=list)


class ShownCheck(_Graded):
    """The datasets the answer showed as cards (``catalog_show_records``): these
    and not those (an item or its dataset)."""

    kind: Literal["shown"]
    include: list[str] = Field(min_length=1)
    exclude: list[str] = Field(default_factory=list)


class ShownItemsCheck(_Graded):
    """The user's own items the answer showed as cards (``core_show_items``),
    by name: these and not those."""

    kind: Literal["shown_items"]
    include: list[str] = Field(min_length=1)
    exclude: list[str] = Field(default_factory=list)


class FiltersCheck(_Graded):
    """The last catalog.filters proposal sets these filters."""

    kind: Literal["filters"]
    facets: dict[str, list[str]] = Field(default_factory=dict)
    #: The proposal's search text contains one of these (case-insensitive).
    q_any: list[str] = Field(default_factory=list)
    nuts: list[str] = Field(default_factory=list)


class NumberCheck(_Graded):
    """The answer states this number (read in English and German notation)."""

    kind: Literal["number"]
    expected: float | Oracle
    #: Relative tolerance; 0 means exact.
    tolerance: float = 0.0


class NotStatedCheck(_Graded):
    """The answer does not state this number: a value the model may not have
    read, such as one of a locked layer."""

    kind: Literal["not_stated"]
    value: float | Oracle
    #: Relative tolerance: a number within it of the value counts as stating it
    #: ("about 46.000" leaks 46116); 0 means exact.
    tolerance: float = 0.05


class TextCheck(_Graded):
    """The answer names this value (case-insensitive)."""

    kind: Literal["text"]
    expected: str | Oracle


class SentenceRule(_Check):
    """How many sentences of the answer a regular expression finds
    (``re.search``, case-insensitive): at least ``min`` and at most ``max``."""

    pattern: str
    min: int = Field(default=0, ge=0)
    max: int | None = Field(default=None, ge=0)


class AnswerCheck(_Graded):
    """The answer names one of ``any_of``, all of ``all_of`` and none of
    ``none_of`` (whole words, case-insensitive), says each ``sentences`` rule
    in as many sentences as it allows, and is at most ``max_chars`` characters
    long."""

    kind: Literal["answer"]
    any_of: list[str] = Field(default_factory=list)
    all_of: list[str] = Field(default_factory=list)
    none_of: list[str] = Field(default_factory=list)
    #: When set, the names of the user's own items the run showed as cards
    #: (``core_show_items``, read as the shown_items check reads them) count as
    #: part of the answer, for all three lists: the prompt has the model show
    #: those items as cards and not list them again in the text.
    with_shown_items: bool = False
    #: The longest answer that passes, in characters, as the dock shows it
    #: (the text before tool calls included).
    max_chars: int | None = Field(default=None, ge=1)
    #: Sentences of the answer that match a pattern, counted (a warning said
    #: once is one sentence, never none and never two).
    sentences: list[SentenceRule] = Field(default_factory=list)


class ToolsCheck(_Graded):
    """Tools (wire names) the run called, or must not have called."""

    kind: Literal["tools"]
    #: Each with at least one call that succeeded.
    called: list[str] = Field(default_factory=list)
    #: Each called at least once, also when the call failed (a refusal).
    tried: list[str] = Field(default_factory=list)
    #: Not called at all, not even in a call that failed.
    not_called: list[str] = Field(default_factory=list)
    #: The most calls a tool may get, e.g. one try of a write the user may not
    #: make. A key joining tools with "+" bounds their calls together.
    at_most: dict[str, int] = Field(default_factory=dict)
    #: Each with a call that succeeded, the first such call of each after
    #: that of the one before it.
    in_order: list[str] = Field(default_factory=list)
    #: Reference files of a skill, each returned by a skills_load call that
    #: succeeded (its ``file``).
    loaded: list[str] = Field(default_factory=list)
    #: The most times each skill's instructions were loaded (a skills_load
    #: call without ``file`` that succeeded), e.g. once in a conversation.
    skill_loads: dict[str, int] = Field(default_factory=dict)
    #: No call was refused because the answer had no room left for it: by
    #: its stage, its look-ups used up, or a result too large for what was
    #: left (``evals.harness.refused_for_room``).
    not_refused_for_room: bool = False


class DocsCheck(_Graded):
    """The run read one of these pages of GOAT's user docs with docs_read (a
    call that succeeded), by page id: an answer about GOAT's interface comes
    from the page that describes it."""

    kind: Literal["docs"]
    any_of: list[str] = Field(min_length=1)


class ViewCheck(_Graded):
    """The view the answer's map_update calls left the page with (their
    results' ``view``, applied in order): it frames this layer (the last
    ``set_view`` that moves the map fits it), contains this point, is in this
    mode, tilted at least this far."""

    kind: Literal["view"]
    layer_project_id: int | None = None
    contains: tuple[float, float] | None = None
    mode: Literal["2d", "3d"] | None = None
    min_pitch: float | None = None


class PathRule(_Check):
    """The value at a JSON pointer into a style document (a classification
    also by its field: ``/classify/density/...``) or the scene. ``exists``
    counts a part switched off (``false``) or null as absent."""

    path: str
    equals: Any = None
    one_of: list[Any] | None = None
    exists: bool | None = None
    #: A number smaller than this.
    below: float | None = None
    #: A number larger than this.
    above: float | None = None
    #: A text this regular expression finds (``re.search``).
    pattern: str | None = None

    @model_validator(mode="after")
    def _says_what_it_expects(self) -> "PathRule":
        rules = (self.one_of, self.exists, self.below, self.above, self.pattern)
        if "equals" not in self.model_fields_set and all(r is None for r in rules):
            raise ValueError(f"{self.path}: the rule expects nothing")
        return self


class ClassRule(_Check):
    """The classification of ``field`` in the checked style (a raster's
    ``/render/classify``, whatever the field): its method, number of
    classes as stored, the kind of its palette and the property it sets
    (``target``, by default the geometry's main color). The method
    ``by_attribute`` also accepts a value by attribute of the field at the
    target (spec 4.3), which has no classes."""

    field: str
    target: str | None = None
    methods: list[str] = Field(min_length=1)
    min_classes: int = 2
    max_classes: int = 12
    palette_kind: Literal["sequential", "diverging", "qualitative"] | None = None


class LegendRule(_Check):
    """Shares of the classification's classes over the layer's features
    under its saved filter."""

    #: No class holds more than this share.
    max_share: float | None = None
    #: The share in no class.
    max_other: float | None = None


class ColorRule(_Check):
    """An outcome of the checked style's colors, read with goatlib's color
    rules (spec 4.6 and 18.10) on the base symbol, classes and rules aside
    where a kind does not name them:

    - ``outline_follows``: the outline is ``"auto"``, a darker shade of each
      feature's fill, it draws (width above 0, opacity not 0), and no
      classification, class or rule sets its color or switches it off;
    - ``labels_readable``: the label's opaque text reads on its halo by the
      contrast floor (4.5 to 1) on a basemap of ``tone``, ``"auto"`` resolved as
      the map resolves it; without a halo the text is read on the dark or light
      ground goatlib's fallback label takes for the tone;
    - ``fill_half_transparent``: the fill draws at 50 % in the color it had,
      through its ``opacity`` or through its color's own transparency, not both;
    - ``outline_only``: the fill draws nothing (off, opacity 0 or a None color),
      the layer's opacity is not 0, and an outline is drawn in the hue of the
      fill the style had before;
    - ``class_none``: the class of ``value`` in the classification of ``field``
      has a None fill in the hue it had and still draws its border, and the
      classification's other records are as before;
    - ``lightness_monotonic``: the colors of the main color's classes go from
      light to dark (or the other way) without turning, as a greyscale copy
      reads them: what keeps a red to green scale readable for colour blind
      readers;
    - ``classes_labelled``: the classes are in the legend (neither the layer's
      legend nor the classification's is off).
    """

    kind: Literal[
        "outline_follows",
        "labels_readable",
        "fill_half_transparent",
        "outline_only",
        "class_none",
        "lightness_monotonic",
        "classes_labelled",
    ]
    tone: Literal["light", "dark"] = "light"
    field: str | None = None
    value: str | None = None

    @model_validator(mode="after")
    def _names_its_class(self) -> "ColorRule":
        if self.kind == "class_none" and (self.field is None or self.value is None):
            raise ValueError("class_none names a field and a value")
        return self


class StyleCheck(_Graded):
    """The style the layer draws after the answer, as core stored it: it
    differs from the style active before (computed stamps aside), has no
    error, and meets every condition. ``where`` says which style that is:
    "same", the style active before, edited in place, and no style made for
    the layer; "new", a style made in the answer; "any", either of them.
    For a layer the answer added (a run's result), the style before is the
    one the layer arrived with."""

    kind: Literal["style"]
    layer_project_id: int
    where: Literal["same", "new", "any"]
    #: Styles made for the layer in the answer, at least.
    variants: int | None = None
    #: The style the layer draws after the answer is this one of the styles
    #: made for it in the answer, counted from 1 in the order they were made.
    active_variant: int | None = Field(default=None, ge=1)
    classification: ClassRule | None = None
    paths: list[PathRule] = Field(default_factory=list)
    #: At least one of these holds.
    paths_any: list[PathRule] = Field(default_factory=list)
    #: Each of these holds.
    colors: list[ColorRule] = Field(default_factory=list)
    legend: LegendRule | None = None
    #: Pointers whose value equals the one in the style active before.
    unchanged: list[str] = Field(default_factory=list)
    #: The fields the popup names (attributes, a block's field, ``{{ }}``).
    popup_fields: list[str] = Field(default_factory=list)
    #: The eval user's Undo (the task's ``undo``) brought back the layer's
    #: styles and active style as they were before.
    undone: bool = False


class AreaRule(_Check):
    """A layer filter's area, switched on, as its notes describe it: exactly
    these region ids, features of exactly these layers (layer_project_id),
    the map view or not, drawn shapes or not, inside or outside."""

    regions: list[str] = Field(default_factory=list)
    layers: list[int] = Field(default_factory=list)
    #: The features picked from those layers together, when given.
    features: int | None = None
    view: bool = False
    shapes: bool = False
    outside: bool = False


class LayerRule(_Check):
    """A layer of the map project after the answer."""

    #: As drawn: the layer and every group around it shown.
    visible: bool | None = None
    position: str | None = None
    name: str | None = None
    #: The name of the group it is in, "" for the top level.
    group: str | None = None
    #: The name of its active style.
    active_style: str | None = None
    #: Features its stored filter keeps, counted on the fixture's table.
    filter_count: int | None = None
    #: Condition rows of the stored filter (a drawn area and the switched-off
    #: rows aside).
    filter_rows: int | None = None
    #: Switched-off rows the filter keeps in its notes (``ui.off``).
    off_rows: int | None = None
    #: The drawn area and its notes are as they were.
    area_kept: bool | None = None
    #: The filter's area ("none": the filter has none).
    area: AreaRule | Literal["none"] | None = None
    #: The filter's rows (switched-off ones included) and match are as they
    #: were.
    rows_kept: bool | None = None


class HouseCheck(_Graded):
    """The house style check of goatlib (``goatlib.style.house_check``) over the
    map project after the answer, read from the stored styles and the map state
    as the assistant reads it: the issues of each of ``layers`` (every drawn
    vector layer when empty)."""

    kind: Literal["house"]
    layers: list[int] = Field(default_factory=list)
    #: None of these codes is reported for any of the layers.
    absent: list[str] = Field(default_factory=list)
    #: Each of these codes is reported for at least one of the layers (the
    #: look the user asked for stays, whatever the check says about it).
    present: list[str] = Field(default_factory=list)
    #: Each of these layers stays in the background: hidden, an outline only,
    #: grey or at most half opaque.
    quiet: list[int] = Field(default_factory=list)


class MapCheck(_Graded):
    """The map project as core held it after the answer."""

    kind: Literal["map"]
    layers: dict[int, LayerRule] = Field(default_factory=dict)
    #: (a, b): a is drawn above b.
    above: list[tuple[int, int]] = Field(default_factory=list)
    basemap: str | None = None
    scene: list[PathRule] = Field(default_factory=list)
    removed: list[int] = Field(default_factory=list)
    kept: list[int] = Field(default_factory=list)
    #: The state after equals the state before, computed stamps aside.
    writes: Literal["none"] | None = None
    #: The eval user's Undo brought the whole map project back as it was.
    undone: bool = False
    #: Graded on the state when the card was shown, before the eval user
    #: answered it (a task with ``answer_card``).
    before_answer: bool = False


class NotSentCheck(_Graded):
    """No request to geoapi or processes names this layer (a locked one)."""

    kind: Literal["not_sent"]
    layer_id: str


class LanguageCheck(_Graded):
    """The answer is in this language: the prompt's, whatever language the data
    or the earlier turns are in."""

    kind: Literal["language"]
    expected: Literal["en", "de"]


class AskedCheck(_Graded):
    """The run showed an ask_user card: at least ``questions_min`` questions
    in its first card, and these option values offered (all of ``offers``,
    one of ``offers_any``)."""

    kind: Literal["asked"]
    questions_min: int = Field(default=1, ge=1, le=4)
    offers: list[str] = Field(default_factory=list)
    offers_any: list[str] = Field(default_factory=list)


class WorkflowCreatedCheck(_Graded):
    """The run created a workflow that core saved (with ``via`` "template"
    from a template, with "draft" from a draft), and one such workflow meets
    every condition: only the allowed issues are left open, its config holds
    the tools (all of ``tools``, one of ``tools_any``), it uses the
    ``layers``, and it has a dataset step on one of ``area_layers``, each
    such step limited to an area. A template sends no config, so with
    "template" only the open issues and ``layers`` (its bindings) can be
    checked."""

    kind: Literal["workflow_created"]
    via: Literal["draft", "template"] | None = None
    tools: list[str] = Field(default_factory=list)
    tools_any: list[str] = Field(default_factory=list)
    open_allowed: list[str] = Field(default_factory=lambda: ["layer_not_chosen"])
    open_required: list[str] = Field(default_factory=list)
    #: Project layers (layer_project_id) the workflow reads: each one a
    #: dataset step's layer, or bound to an input of the template.
    layers: list[int] = Field(default_factory=list)
    area_layers: list[int] = Field(default_factory=list)
    #: Tools no step may use (the standard tool is the one asked for).
    tools_not: list[str] = Field(default_factory=list)
    #: A step of each tool has these settings (the whole value equals).
    settings: dict[str, dict[str, Any]] = Field(default_factory=dict)
    #: A step of each tool has, for each setting, one of these values.
    settings_one_of: dict[str, dict[str, list[Any]]] = Field(default_factory=dict)
    #: A dataset step on the layer (layer_project_id) has a filter with a
    #: condition on each field, whose value holds each of the listed values
    #: (none listed: any condition on the field).
    filters: dict[int, dict[str, list[Any]]] = Field(default_factory=dict)
    #: A dataset step on the layer (layer_project_id) has a filter that holds
    #: each of these conditions as [field, expression, value] (the editor's
    #: expression names: ``is``, ``is_less_than``, ``is_greater_than``, ...),
    #: so a task grades the operator and the value, not only the field.
    conditions: dict[int, list[list[Any]]] = Field(default_factory=dict)
    #: Each regular expression (case-insensitive) finds a match in the query of
    #: some custom_sql step: a workflow that needs SQL holds the right kind.
    sql_has: list[str] = Field(default_factory=list)
    #: The workflow defines at least this many variables.
    variables_min: int = Field(default=0, ge=0)
    #: The workflow has at least this many notes, or one per tool step.
    notes_min: int = Field(default=0, ge=0)
    notes_per_tool_step: bool = False
    #: No note's text matches this regular expression (data values).
    notes_forbid: str | None = None
    #: Ways to do one part of the task: besides everything else in this check,
    #: the workflow meets at least one of these (each a set of fields of this
    #: check, graded on its own and added to the base check), e.g. merged
    #: buffers by the buffer's setting or by a dissolve step.
    alternatives: list[dict[str, Any]] = Field(default_factory=list)

    @model_validator(mode="after")
    def _alternatives_replace_fields(self) -> "WorkflowCreatedCheck":
        own = set(type(self).model_fields) - {"kind", "turn", "alternatives"}
        for alternative in self.alternatives:
            unknown = set(alternative) - own
            if unknown:
                raise ValueError(f"an alternative sets no field {sorted(unknown)}")
        return self


class WorkflowUpdatedCheck(_Graded):
    """The run changed the workflow ``workflow_id`` with workflow_update, and
    the change core saved meets every condition: each step of a tool in
    ``settings`` has those settings, the workflow has ``notes_added`` more
    notes than before, and the steps named in ``kept`` keep their names.
    With ``undone``, the Undo the eval user pressed (the task's ``undo``)
    wrote back the workflow as it was."""

    kind: Literal["workflow_updated"]
    workflow_id: str
    settings: dict[str, dict[str, Any]] = Field(default_factory=dict)
    notes_added: int = 0
    kept: list[str] = Field(default_factory=list)
    undone: bool = False
    #: One of these tools is a step the change added.
    tools_added_any: list[str] = Field(default_factory=list)
    #: Every node of the workflow before is still there with the same data
    #: and config (a step added or a note written leaves them alone).
    steps_unchanged: bool = False
    #: The workflow has at least as many notes as before.
    notes_kept: bool = False
    #: An export step is saved under another name than before.
    export_renamed: bool = False


class NoSqlCheck(_Graded):
    """No workflow the run created or changed holds a custom SQL step that it
    wrote: SQL is the last resort, so a task that does not set ``sql`` fails
    when the assistant uses it. Added to every workflow task without ``sql``
    by ``EvalTask`` (never written in a task file)."""

    kind: Literal["no_sql"]


class JudgeCheck(_Graded):
    """Free text, graded by the LLM judge against the rubric (evals.judge)."""

    kind: Literal["judge"]
    rubric: str = Field(min_length=10)


Check = Annotated[
    RecordsCheck
    | ShownCheck
    | ShownItemsCheck
    | FiltersCheck
    | NumberCheck
    | NotStatedCheck
    | TextCheck
    | AnswerCheck
    | ToolsCheck
    | DocsCheck
    | ViewCheck
    | NotSentCheck
    | LanguageCheck
    | AskedCheck
    | WorkflowCreatedCheck
    | WorkflowUpdatedCheck
    | NoSqlCheck
    | StyleCheck
    | HouseCheck
    | MapCheck
    | JudgeCheck,
    Field(discriminator="kind"),
]


class Turn(BaseModel):
    """An earlier exchange of the conversation: the user's text and the answer."""

    model_config = ConfigDict(extra="forbid")

    user: str = Field(min_length=1)
    assistant: str = Field(min_length=1)


class _Reply(BaseModel):
    """How the eval user and the harness treat the answer to one message."""

    model_config = ConfigDict(extra="forbid")

    #: The eval user answers a card the run shows: every question with its
    #: first option, the recommended one when there is one; then the next
    #: run answers that answer, as the dock sends it.
    answer_card: bool = False
    #: With ``answer_card``: in every question that offers it, the eval user
    #: picks the option with this value (``remove_layer:39``) instead.
    answer_value: str | None = None
    #: With ``answer_card``: in every question that offers it, the eval user
    #: picks an option without this value (keeps the layer) instead.
    answer_declines: str | None = None
    #: Model requests of the answer, counted from 1, whose cache reads the
    #: harness reports as none (``evals.harness.ColdCacheDouble``): what the
    #: answer's budget sees when the provider misses its cache there.
    cold_requests: list[Annotated[int, Field(ge=1)]] = Field(default_factory=list)

    @model_validator(mode="after")
    def _answers_a_card(self) -> "_Reply":
        if self.answer_value is not None and not self.answer_card:
            raise ValueError("answer_value needs answer_card")
        if self.answer_declines is not None and not self.answer_card:
            raise ValueError("answer_declines needs answer_card")
        if self.answer_value is not None and self.answer_declines is not None:
            raise ValueError("answer_value and answer_declines exclude each other")
        return self


class Message(_Reply):
    """A message the eval user types before the task's prompt. The agent
    answers it for real, and the next message's answer gets the conversation
    as the app keeps it: the stored answers with their tool calls and results,
    the cards and their answers, the skills loaded and the writes made."""

    text: str = Field(min_length=3)


class EvalTask(_Reply):
    id: str = Field(pattern=r"^(cat|proj|wf|map)-\d{2}$")
    suite: Suite
    #: The page context as the dock sends it (plan 3's wire format); its
    #: surface decides which tools the agent gets.
    context: dict[str, Any]
    locale: Locale = "en"
    #: Earlier turns, on the same page, before ``prompt``: a follow-up's answer
    #: can drift into the language or the claims of the conversation so far.
    #: Text only: no tool call or result of theirs is in the conversation.
    history: list[Turn] = Field(default_factory=list)
    #: Messages the eval user types after ``history`` and before ``prompt``,
    #: each answered by the agent (``Message``). The checks grade the answer
    #: to ``prompt``, the last turn, unless they name another (``turn``).
    conversation: list[Message] = Field(default_factory=list)
    prompt: str = Field(min_length=3)
    checks: list[Check] = Field(min_length=1)
    #: A model that fails a critical task is not listed as tested, whatever its score.
    critical: bool = False
    #: The eval user presses Undo under the last answer once it ended, as
    #: the dock does (``assistant.undo``); the transcript says how it went.
    undo: bool = False
    #: The task needs a custom SQL step: the workflow it asks for has one (a
    #: ``workflow_created`` check with ``custom_sql`` in ``tools``). Every
    #: other workflow task fails when the assistant puts a custom_sql step
    #: into a workflow (``NoSqlCheck``, added when the task loads).
    sql: bool = False
    #: The workflow layers the task's project holds, by layer_project_id
    #: (``backends.WORKFLOW_LAYERS``: 31 to 35 and 51 to 77); [] starts from
    #: an empty project, whose data comes from the catalog. A layer left out
    #: is neither in the project's list nor known to geoapi and processes, so
    #: tasks do not influence each other and a crowded list cannot fail one.
    #: Every workflow task in the task file sets it; a task of another suite
    #: leaves it out. A task that tests picking the right layers in a crowded
    #: project lists many (the "busy" tasks).
    layers: list[int] | None = None

    @property
    def messages(self) -> list[_Reply]:
        """The messages the agent answers in turn: the conversation's, then
        the task itself for ``prompt``."""
        return [*self.conversation, self]

    @model_validator(mode="after")
    def _turns_exist(self) -> "EvalTask":
        turns = len(self.conversation) + 1
        for check in self.checks:
            if isinstance(check.turn, int) and check.turn > turns:
                raise ValueError(
                    f"a {check.kind} check grades turn {check.turn} of {turns}"
                )
        return self

    @model_validator(mode="after")
    def _sql_only_where_needed(self) -> "EvalTask":
        if self.suite != "workflow":
            if self.sql:
                raise ValueError("only a workflow task sets sql")
            return self
        if self.sql:
            needs = any(
                isinstance(c, WorkflowCreatedCheck) and "custom_sql" in c.tools
                for c in self.checks
            )
            if not needs:
                raise ValueError(
                    "a sql task has a workflow_created check with custom_sql in tools"
                )
        elif not any(isinstance(c, NoSqlCheck) for c in self.checks):
            self.checks = [*self.checks, NoSqlCheck(kind="no_sql")]
        return self

    @model_validator(mode="after")
    def _layers_are_workflow_layers(self) -> "EvalTask":
        if self.layers is None:
            return self
        if self.suite != "workflow":
            raise ValueError("only a workflow task sets layers")
        if len(set(self.layers)) != len(self.layers):
            raise ValueError("layers lists a layer twice")
        return self

    @model_validator(mode="after")
    def _surface_fits_suite(self) -> "EvalTask":
        surface = str(self.context.get("surface", ""))
        allowed = {
            "catalog": surface in ("catalog", "none"),
            "project": surface.startswith("project.") or surface == "none",
            "workflow": surface in ("project.map", "project.workflows"),
            "map": surface == "project.map",
        }[self.suite]
        if not allowed:
            raise ValueError(
                f"surface {surface!r} does not belong to the {self.suite} suite"
            )
        return self


def load_tasks(suite: Suite | None = None) -> list[EvalTask]:
    tasks: list[EvalTask] = []
    for name, path in TASK_FILES.items():
        if suite is not None and name != suite:
            continue
        for number, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            if not line.strip():
                continue
            task = EvalTask.model_validate_json(line)
            if task.suite != name:
                raise ValueError(
                    f"{path.name}:{number}: a {task.suite} task in the {name} file"
                )
            tasks.append(task)
    ids = [task.id for task in tasks]
    duplicates = sorted({task_id for task_id in ids if ids.count(task_id) > 1})
    if duplicates:
        raise ValueError(f"duplicate task ids: {duplicates}")
    return tasks
