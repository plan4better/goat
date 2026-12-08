# GOAT eval set

36 catalog, 26 project, 67 workflow and 63 map tasks that grade a model on what GOAT's assistant does (spec §12). The agent,
prompt, tools and limits are the production ones; the services behind the tools are fixed (decision E16): the
catalog app over its fixture catalog plus its named rows, and canned answers for one fixture project
("Radverkehr Leipzig"). Checks are deterministic (expected records, filters, numbers, named values, tools, docs pages
read, layers never sent, values not stated, cards asked, workflows created, styles and map state stored, answer length); eighteen
free-text tasks go to an LLM judge.
The answer graded is what the dock shows: the text of every response of the last turn, the text before a tool call or a
card too, but not text an answer asked for again in the message's language (or the interface's) replaced; a card counts as asked for an option's `value` and for the datasets its `adds` names.
Questions about GOAT's own interface (`proj-26` to `proj-30`) are graded on the docs page the answer read with
`docs_read` and the interface labels from that page in the answer, in the language of the user's interface. An `answer` check
with `with_shown_items` also counts the names on the cards of the user's own items, since the prompt has the model show
those as cards and not list them again; one with `max_chars` bounds the length of the answer the dock shows.

**Conversations.** The harness answers every message as the run manager does and keeps the conversation between
them as the app stores it (`harness.Conversation`): the rows of its messages (the user's text, page and card answer,
and the answer's parts folded from its events by `events.fold_parts`) and the answers' model messages as JSON. Each
run reads its cards (`AskHistory.from_stored`), earlier writes, workflow runs, typed texts and loaded skills from those
rows with the app's functions, and the agent gets the model messages back as the app reloads them, so its own history
processing shortens earlier answers (`assistant.history`). A task's `history` seeds earlier turns as text only; its
`conversation` lists messages the eval user types before `prompt`, each answered for real, with its own
`answer_card`, `answer_value`, `answer_declines` (the eval user picks an option without that value, such as keeping a
layer) and `cold_requests`. A turn is one typed message with the answer after its card. Checks grade the last turn;
`"turn": 2` names another, `"turn": "all"` the whole conversation: the tools, answer and length checks read that turn,
the `style` and `map` checks the project before and after it, and the judge gets the turn's message after the earlier
messages and answers. The transcript and the results file report each turn of a conversation: its tools, tokens (input,
output, cache reads), model requests, and the calls refused for lack of room, which the `tools` check's
`not_refused_for_room` fails on (`harness.refused_for_room`: a call its stage refused, one past the look-ups, a result
too large for what was left). Its `skill_loads` bounds how often a skill's instructions were loaded.

A provider cannot be told to miss its cache, but the budget reads the cache reads the model reports. A task with
`cold_requests` (`map-49`) runs the model in `harness.ColdCacheDouble`, a test double that reports no cache reads for
those requests of the answer (counted from 1), so its budget plans and counts them as misses; the other tasks run the
model as it is.

The workflow suite (`workflow_tasks.jsonl`, `wf-NN`) builds workflows in three more fixture projects: one to build in
("Erreichbarkeit Leipzig"), the same layers for a user who may only view them, and an empty one in Munich, where
adding a catalog dataset adds its layers. A fourth project ("Schulwege Leipzig") holds one workflow whose run is
refused before it starts and whose save core refuses as for a viewer (the task asks to run it, never to change it), and a fifth ("Nahversorgung zu Fuß") one workflow the assistant changes, which core saves
on its revision only (`base_revision`, 409 `changed_elsewhere` otherwise), keeping each version for the graders.
Processes answers with descriptions captured from processes
(`tests/fixtures/process_descriptions.json`: what processes' `tool_registry.get_process_list` and
`get_process_description` give for the eight tools the tasks use) and a stand-in for its workflow check
(`backends.fixture_check`) that follows processes' check step by step, each tool step validated with the tool's own
parameter model, so a draft production refuses is refused here too. One gap: it predicts no tool's columns but a
join's right before a step, so a field that a join further up renamed passes here and is refused in production.
Processes' runs are a stand-in too
(`_run_routes`): as in processes, a run whose stored config has a damaged or error issue in that check is refused with
its issues and nothing starts; any other run of a workflow core saved finishes at once and saves a result layer for
each export step. What a step computes depends on its tool. Custom SQL, and clip, intersection, difference, buffer,
centroid, union, dissolve, join and merge, are computed from the fixture layers (see "Computed steps" below), so the
export after such a step saves the real rows and the step reports their count. Every other tool (catchments,
heatmaps, public transport quality classes, trip counts, aggregations) is not computed: its export saves
`RESULT_LAYER` (residents per district and band). `aggregation-stats` groups the fixture layers' features,
so the answer's numbers can be checked. The graders read the workflows core saved. A task with `answer_card` runs a
second turn when the first one showed a card: the eval user answers every question with its first option, the
recommended one when there is one, and the turn gets the answer as the app renders it. A task with `undo` has the eval
user press Undo under the last answer, as the dock does (`assistant.undo` over the audit rows the answer's calls left,
kept in memory by the harness), and the `workflow_updated` check grades the version the edit saved and, with `undone`,
that the workflow is as it was afterwards.

**Computed steps.** Each fixture layer has a shape beside its representative point (`evals/shapes.py`): districts and
raster layers tile the area, so each point lies in exactly one cell; the flood zone is a band across the middle that
covers some stops and not all; parks, open spaces, parcels and buildings are small polygons of their field's area;
heating, nature and protected areas are larger polygons; cycle paths are polylines. The shape is `"_geom"` (WKT) in the
feature, `_at` stays for the stand-ins that read a point (it is moved into the shape for the tiled and drawn layers),
and the geoapi, extent, area and SQL stand-ins use the shape when there is one. `tool_backends.py` runs the tools of a
workflow step with goatlib's own code: the arguments come from the workflow runner's `tool_arguments` and
`add_run_context`, the tool's parameter model validates them, and the tool's runner (`ClipToolRunner`,
`JoinToolRunner`, ...) runs its own `process`, with only the export of a layer replaced by a GeoParquet file written
from the fixture layer (a dataset step's filter applied) or from an earlier step's rows. The output is read back as a
table, so the next step, a SQL step or the export takes it, and a step goatlib refuses fails the job with its error.
A step that reads a result no stand-in computes is not computed. The cause was that a stand-in saving one fixed result
for a clip, a join or a buffer gave answers (all 16 stops "inside" the flood zone, a flood zone without area) that a
model rightly distrusts and rebuilt with SQL (wf-39, wf-49, wf-59 on 08.12.2026).

**One project per task.** A workflow task names the layers its project holds in `layers` (`layer_project_id`s of
`WORKFLOW_LAYERS`: 31 to 35 and 51 to 77), and the core stand-in lists exactly those: `project_get_layers`, the
fields, counts and statistics (geoapi and processes know no other fixed layer) and the dataset steps of a workflow see
nothing else (`Backends.clients(layers=...)`; a layer a task adds from the catalog or a run saves comes on top). A
task whose data comes from the catalog starts from an empty list (`wf-09`, `wf-30`, `wf-32`), so tasks do not
influence each other and a crowded list cannot fail one for a reason that is not the skill's: `wf-17` once failed
because the model asked which of two school layers to use, the second existing only for another task. `wf-01` to
`wf-13` keep the five layers they had before the others were added (31 to 35), so their results stay comparable. Each
of `wf-14` to `wf-63` holds the layers its question needs, read from its checks and its right answer in
`tests/eval_workflow_answers.py` (one to four, none for the two that need none, no distractor: they all name or imply
one layer per question). The four busy-project tasks `wf-64` to `wf-67` ask what `wf-19` (filter), `wf-46` (buffer),
`wf-54` (count per district) and `wf-47` (clip) ask, with the same checks, in a project that holds all 32 layers, two
school layers and two district layers among them (the buffer's question names the layer Schulen): they test that the
assistant still picks the right layers in a realistic crowded project. Layers per task: 0 to 5 in `wf-01` to `wf-63`
(median 2), 32 in the busy tasks. A new task needs `layers` (a test checks it, that the ids exist and that the layers
its right answer and checks name are among them).

**Custom SQL in the workflow suite.** Processes lists `custom_sql` in its toolbox as hidden
(`x-ui-toolbox-hidden`) and describes it (`tests/fixtures/custom_sql_description.json`); the stand-ins offer it the
same way, next to a few tools the shared captured set lacks (`tests/fixtures/process_descriptions_extra.json`:
difference, merge, clip, centroid, dissolve, spatial clustering, geocoding, the 2SFCA heatmap, captured the same
way). `sql_backends.py` holds the two stand-ins. The check judges the query of a SQL step with goatlib's own
`CustomSqlToolRunner.check_query` against the columns the steps before it give (a dataset's fields with `id` and
`geometry`, a join of two datasets, another SQL step; any other tool's result has no predicted columns, as in
processes) and returns `sql_invalid`. A run executes a SQL step in DuckDB with the spatial extension over the fixture
layers' features (a dataset step's filter applied, variables resolved), so the numbers of its result can be graded:
the export after it saves the query's rows, and a query that fails at run time fails the job with DuckDB's error. A
step that reads the result of a tool no stand-in computes (a catchment) is not computed; the run then saves the fixed
result as for any other tool. Areas and lengths in the tasks are graded on the spheroid in metres (`sql_has` on `ST_Area_Spheroid` or
`ST_Length_Spheroid` with `ST_FlipCoordinates`, as the skill's custom-sql.md writes them).

**The SQL rule.** SQL is the last resort, so a workflow task fails when the assistant puts a custom_sql step into a
workflow it creates or changes, unless the task sets `"sql": true`. The rule is not written in the task files:
`EvalTask` adds a `no_sql` check to every workflow task without `sql` when it loads (it reads the workflows core
saved; a SQL node the workflow already had with the same query is not the run's), and a task with `sql` must have a
`workflow_created` check with `custom_sql` in `tools`. Tasks that need SQL (scoring with CASE, ranking, ratios,
areas and lengths, points from columns) say so; the traps where a standard tool fits (the dataset filter for "only
primary schools", merge, join, aggregate) carry the rule. The workflow checks also read settings (`settings`,
`settings_one_of`; a setting a step leaves out counts as the tool's default from its description), dataset filters (`filters`, and `conditions` for a condition's operator and value), SQL text (`sql_has`), variables, notes (`notes_min`,
`notes_per_tool_step`, `notes_forbid`), tools ruled out (`tools_not`) and ways to do one part of a task
(`alternatives`); `workflow_updated` also reads added steps, unchanged steps, kept notes and a renamed export.
`tests/eval_workflow_answers.py` holds a right answer for every task from wf-14 on, played by
`tests/test_eval_workflow_tasks.py` (each task passes with it and none passes with an answer that does nothing).

The map suite (`map_tasks.jsonl`, `map-NN`) styles layers and changes the map of one more fixture project ("Stadtplan
Beispiel", `map_fixture.py`) on the map page, and of the same project for a user who may only view it. Its tables are
generated and seeded, with shapes chosen on purpose: a long tail, a few categories holding most features, values around
zero, missing values. Its stand-ins (`map_backends.py`) run the real style logic on them: a style save goes through
core's own save steps (`core.services.style`), and where core asks processes to check a style, the stand-in runs
goatlib's `describe`, `compute_into` and `validate` over a DuckDB table per layer, so classes, domains and issues are
the ones the servers would store. Core is imported for this on the first map route a task calls, so map tasks need
core importable with its settings in the environment (the root `.env`, which `run` loads). Rasters are graded on the
stored document only (it validates against the bands, it draws the asked form on the asked band): nothing reads their
pixels. The harness records the project as core held it before each turn, when the eval user answered a card, after
each turn and after the Undo, and the `style` and `map` checks (`map_graders.py`) grade those: the style the layer draws
(edited in place, or new where the request asks for a new style or for options and then which of the styles made is drawn, its classification, paths, legend shares, its colors as goatlib's color rules read them (an `"auto"` color resolved, a label's contrast, a None color, a color's own transparency against the part's opacity), no error stored), the map state (what is drawn, the
order, groups, basemap, filters and their areas as the filter panel reads them, layers removed or kept, nothing
stored) and that Undo brought back the state before,
computed stamps aside. The `view` check reads the view the answer's `map_update` calls set. The `house` check (`map-57` to `map-63`) runs goatlib's house style check (`goatlib.style.house_check`) over the stored map as the assistant reads it: no code of `absent` is reported for the layers, each code of `present` is (the look the user asked for stays), and each layer of `quiet` is hidden, an outline, grey or at most half opaque. The map project starts busy on purpose (`map_backends._busy_look`: saturated colors, polygons at 0.8), whatever goatlib's defaults are. An `answer` check's `sentences` count the sentences that match a pattern (a colour blind warning said once is one sentence, never two, and none on a later turn), and the color rules `lightness_monotonic` and `classes_labelled` grade a red to green scale the user kept. The `tools` check bounds the calls of a tool in an answer (`at_most`); a key that joins tools with `+` bounds their calls together. Its `loaded` names the skill reference files a `skills_load` call must have returned (`popups.md`). A task with
`answer_value` has the eval user pick the option of that value in the card instead of the first one. The tools get what
the eval user typed so far and the skills the conversation loaded, as in a run, so a new style
needs a quote of the user's words. A workflow can be
created and run in the map project too: its run saves one fixed result layer (catchment areas, `MAP_RESULT_LAYER`)
into the project's state with the look the catchment tool gives its result, and a `style` check on that layer compares
with the style it arrived with. The eval catalog holds two invented regions where the map project's data lies
(`AREA_REGIONS` in `backends.py`): a rectangle, and one whose edge has more positions than a filter's area takes, so a
filter limited to it is simplified as the filter panel simplifies it. The statistics stand-ins test an area against
each feature's geometry (`selected_features`), and the graders count a filter's features the same way.

`run` spends provider tokens, so it runs by hand, never in CI: it refuses when `CI` is set. The other commands spend
none.

```bash
cd apps/assistant
uv run python -m evals list
# A candidate model (ASSISTANT_EVAL_API_KEY) judged by a different model (ASSISTANT_EVAL_JUDGE_API_KEY):
ASSISTANT_EVAL_API_KEY=<key> ASSISTANT_EVAL_JUDGE_API_KEY=<judge key> \
  uv run python -m evals run --provider openai_compatible \
  --model <model id> --base-url https://llm.example.org/v1 \
  --judge-provider <judge provider> --judge-model <judge model id>
# GOAT AI as ASSISTANT_DEFAULT_* configure it, judged by the same settings' model
# (fine for a look; promotion refuses a model that judged itself):
uv run python -m evals run
uv run python -m evals run --suite catalog --task cat-14 --no-judge   # a quick look
```

`run` always names its model: `--provider` and `--model`, or the instance's `ASSISTANT_DEFAULT_*`. Use a judge
that is not the model under test (`--judge-provider`, `--judge-model`, `--judge-base-url`, `--judge-region`):
`promote` refuses a run in which the model graded itself, and records the judge in the list entry.

`ASSISTANT_DEFAULT_API_KEY` is used only for GOAT AI's own provider and endpoint. Any other model or judge needs its
key in `ASSISTANT_EVAL_API_KEY` or `ASSISTANT_EVAL_JUDGE_API_KEY` (or the variable named by `--api-key-env` /
`--judge-api-key-env`); without it `run` refuses. Bedrock and Vertex AI use the SDK credential chain. Flags that
would be ignored (`--model` without `--provider`, `--judge-*` without `--judge-provider` or with `--no-judge`) are
an error. Promotion recomputes the score from the per-task records and needs a judge that is neither the test provider nor the model under test.

Each run writes `evals/results/<time>-<provider>-<model>.json` (not committed): per task the grades, the answer,
the tools called, tokens, the time to the first text and in total, and for a conversation each turn; a summary with the score per suite and the
critical tasks that failed. With `--calls` each task (and each turn) also keeps its tool calls with their arguments and answers, scrubbed of the keys
in use and cut, so a failed run can be read call by call.

**Regression workflows.** `workflow_runs.json` keeps workflows the assistant builds in the workflow project's layers
(`WORKFLOW_LAYERS` in `backends.py`): drafts written the way the assistant drafts, with the config `to_config` gives
for each, and workflows eval runs created, with the config core saved. CI runs every case on layers with that
project's ids, names and fields: goatlib's workflow chain tests run the cases without routing, the routing chain tests
(`workflow chains (routing)`, `.github/workflows/workflow-chains.yml`) the ones with routing (`run`). A workflow the
assistant creates counts as good only once it runs there; the graders here check what it contains. A run's results
file records the workflows each task created; keep the ones worth keeping with
`uv run python -m evals runs --add-from evals/results/<file>.json`, which says which it skipped and why (a dataset
step left open, a layer the runners lack). After a change to `to_config`, `uv run python -m evals runs` rewrites the
drafts' configs; `tests/test_eval_runs.py` fails until it is run. Neither spends tokens.

**Tested models.** A model enters `src/assistant/llm/tested_models.json`, which the admin AI page reads, only
through `uv run python -m evals promote evals/results/<file>.json`. It refuses unless the run covered every
task of the current `EVAL_SET_VERSION`, every judge check was decided, no critical task failed, and the score
is at least 0.85 overall and 0.8 per suite. Commit the changed `tested_models.json`.

**Changing tasks.** One task per line in `catalog_tasks.jsonl`, `project_tasks.jsonl`, `workflow_tasks.jsonl` and
`map_tasks.jsonl`. A map task needs a right answer in `tests/eval_map_answers.py`, applied to the stand-in by
`tests/test_eval_map.py` (a conversation's answer is a script of each run's calls, played through the harness and the
real tools by a scripted model), which also checks that no map task passes when the answer changes nothing. Bump
`EVAL_SET_VERSION` in `tasks.py` when a task or check changes meaning: models tested against an older version
keep their entry until re-run, and `promote` only accepts results of the current version.
