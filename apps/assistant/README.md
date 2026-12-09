# assistant

GOAT's AI assistant service: conversations, detached agent runs and their event streams. Design:
`docs/superpowers/specs/2026-10-01-goat-ai-assistant-design.md`.

Run locally (port 8500): `ASSISTANT_DEFAULT_PROVIDER=test ASSISTANT_DEFAULT_MODEL=demo uv run uvicorn assistant.main:app --port 8500` from `apps/assistant`.
Without `ASSISTANT_DEFAULT_PROVIDER` the service has no default model and reports AI as unavailable.

`/mcp` is the MCP endpoint (Streamable HTTP, stateless, JSON responses): the read-only catalog tools
`catalog_search`, `catalog_describe`, `catalog_get_record`, `catalog_suggest_terms`, `catalog_find_region`. It
replaces the catalog
service's `/mcp`. `ASSISTANT_ENABLE_MCP` switches it, `ASSISTANT_MCP_ALLOWED_HOSTS` is its DNS-rebinding host
allow-list (`*` by default; name the real ingress host in production, as `host` and `host:*` if clients may send a
port). With `AUTH=True` it needs a GOAT bearer token. It takes `POST` only.
An MCP client that signs in through a Keycloak client of its own needs that client in `AUTH_ALLOWED_CLIENTS` when
the list is set: the assistant checks tokens as core does, and core checks them again when a tool passes one on.
Its tool-call audit rows belong to no conversation; the run sweeper deletes them after
`ASSISTANT_MCP_AUDIT_RETENTION_DAYS` (30 by default, at least 1).

Anything about GOAT data (dataset names, ids, counts, field values) comes only from tool results. Other questions
(history, places, planning terms) the model answers from its own knowledge; a detail a planner might rely on, such
as which district a quarter belongs to, is marked as general knowledge that was not checked against data.

Catalog searches filter places by NUTS region (`catalog_find_region`, then `nuts` on `catalog_search`), not by
the place name in the search text, which only matches datasets whose text names the place. NUTS names places in
their own languages, so `catalog_find_region` also knows each NUTS country by its English and German name. Each region
it finds names its parents (state and country, the prefixes of its id, looked up by their exact ids), so a region of
the same name in another state shows where it lies; a part of a city that is not a NUTS region is filtered in the
city's own boundary layer instead (build-a-workflow skill). The dock shows a
dataset card only for what the answer recommends, named with `catalog_show_records`: an answer searches several
times, and its first hits are rarely the datasets it ends up recommending. The cards come in groups with a one-line
note each, so the answer's text keeps to the purpose, caveats and gaps instead of listing the datasets again.
`core_show_items` does the same for the user's own projects, datasets, bundles and project layers, and for a project's
workflows and print layouts (read with `project_get_workflows` and `project_get_layouts`). `core_find` finds all of
these by name, folder or owner in every space the user can open, shared folders included, through core's
`GET /content/search`, plus matching templates; a search of names alone missed what colleagues share with a team or
the organization. A question for data about a topic or place searches the datasets the user's organization already
has and the catalog in the same step, and the answer shows the organization's first: a planner first wants to know
"we have this already". `core_find` matches names, so a synonym the dataset is not named by misses it. Both tools take only
references; the server reads each one in core or the catalog with the user's sign-in, so a card never shows a name
the model made up or an item the user cannot open. Which buttons a card has is decided by the web app
(`apps/web/lib/assistant/itemActions.ts`), from the item's kind and the page, never by the model: a model reads text
other people wrote, and a button it chose could act on an instruction hidden in that text. Each card has at most one
button: Open a project, or a workflow or layout in its project's Workflows or Layouts view, Zoom to a layer of the open project (anything already in it has no preview, the real map is
beside the dock), or Add to an editable open project, which adds on the click with an Undo notice; the model adds a
dataset of its own choosing only with `project_add_catalog_layer` or `project_add_dataset`, after the user picked it in a card, and a
workflow template it uses brings the datasets the template ships (Write tools and Templates, below). The thumbnail,
owner and last change are read by the web app when the card is shown, with
the user's session, not taken from the tool result: thumbnail links expire, and names of colleagues need not go to the
model provider. For the same reason `core_find` gives an owner's name only where the search matched the owner (the
user typed it) and says "you" for the user's own items. A search result row carries one line of description,
type, publisher, years and a rounded bbox, and only the first page brings facet counts (each facet's most
frequent values), because every later model call of the answer resends them; `catalog_get_record` and
`catalog_describe` have the rest. A search that finds nothing brings a note instead of its empty facet lists: what an
empty result means and when to stop, since a model given only the empty lists searched on with other words until
the answer's budget was gone and could not build the workflow it was asked for. For the same reason, after
`FRUITLESS_SEARCHES` catalog searches in a row of one answer found nothing (`catalog_search` and
`catalog_suggest_terms`, the tools with `ToolSpec.found_nothing`), the answer's next catalog searches are refused
without running (`assistant/tools/toolset.py`); a search that finds something starts the count again, so an answer
can still look for several datasets.

**Asking the user.** `ask_user` shows a card in the dock on every page: up to four questions answered together, two
to four options each, and a free-text field the card adds by itself. It is a general mechanism, not tied to
workflows. The card is a `data-ask` part named by its card id, `ask-` and an id the tool mints (`tools/ask.py`), not
the provider's tool call id, which some providers number per response and so repeat in a later answer; the tool's
stored result carries the card id, by which `asks.AskHistory` finds the card again. A shown card ends the answer
before the model is called again (`runs/turn.py`): a model that reasons before it replies otherwise kept the answer
running while the card already waited; the card's result stays in the history. An answer shows one card: a second
`ask_user` call in the same response runs after the first and is refused, without a card, with a note to put every
question into one card (`tools/toolset.py`). A card is refused the same way after a finished workflow run's result
while no response written after that result holds text (`ToolSpec.report_first`): cards withheld finished runs'
numbers or asked whether to go on, and a response that made the run's call wrote its text before the result. The refusal
says to write the text and the card in one response, since text alone ends the answer. Cards were refused in a loop for
two reasons: at the step that answers, which offered only `ask_user`, a model that meant to call another tool called
`ask_user`, and a model that knew text alone ends its answer kept its card and sent it again without text. So cards are
refused in at most two responses per result (`REPORT_REFUSALS`), a repeat of the card refused before it with a shorter
note, and the gate lets the next one through. A card that fails validation (a placeholder label, say) gets that error
instead, which leaves the count alone. Validation refuses test cards and generic option labels ("Test", "Option 1",
"Erste Option", `asks.LABEL_RULE`): a probe card with such options reached a user. Cards are for what only the user can decide (which of two real options, a removal): the instructions allow at most two
short sentences before one and never a full answer followed by a card, nor a card whose options all lead to the same
result (`prompt.py`), since a complete answer followed by a question card asked the user about what the answer had
already done. A header names a topic within the
chain of picks that answers one request, the cards answered since the user's last typed message (`AskHistory.chain`):
a card with a question under the header of one the user answered in that chain, with a pick or with text, is refused
whatever it offers, while after a typed message a common header ("Zeitraum") may name another topic. A card that
offers again the option picked under the same question is refused across the whole conversation; the refusal names
the answer (`asks.repeated_question`). Models asked a topic again under new labels, mostly when an
answer's look-ups ran out and a card was the way to go on. The refusal says to use the answer, or to ask only what it
left open under a header that names that, so a pick that did not work can still be replaced. A question the user left
open, in a card they answered or by replying in their message instead, may be asked again. A Run question is left
out, the decline too, since each run and each workflow needs a pick of its own and a user who declined may want the
run after all; and a card whose Run pick was used counts no more with any of its questions. A pick without a value or
datasets beside options that add datasets (the skill's "Leave it open") is left out as well: it chose no data, and
every dataset card offers it. A stopped answer keeps the cards and workflows it showed in the history too, so a later answer to the card
finds it, and the writes that finished (a layer added, a workflow created), which exist whether the answer finished or not;
a write it ended in the middle of is kept with a result saying it may have been carried out (`UNFINISHED_WRITE`).
It ends with a note that the user stopped it (or that it was interrupted or failed) and is not to be taken up unless asked
again (`runs.manager.ENDED_NOTES`): without it the next message's answer read the last request as still open and carried it
out first, adding a layer a second time. The user's answer is the next run's message (`RunMessage.answer`): it is checked against the stored card
before anything is stored (a card is answered once), kept with the user message and returned as that message's
`metadata.answer`, and given to the model with the values the card attached (`asks.answer_lines`, in a block of its own
after the user's text, `prompt.with_note`). The card never carries its option values, such as a layer or a catalog id,
to the web: the card part leaves them out (`asks.card_data`), so do the stream and the transcript of the `ask_user` call
(`asks.public_args`), and the stored rows keep them. An option that adds datasets names their ids in `adds`, hidden the
same way, and its `value` can then be a short key: models gave such an option a slug as its value, the add tool found no
pick of the dataset, and the card was asked again. Each id in `adds` is looked up before the card is shown, in the
catalog and, for a UUID, in core as a dataset or a bundle the user can read, as the add tools check them: an id neither
knows refuses the card, so a cut-off id is fixed before the user picks it, and a lookup the service fails for lets the
card through, since the add tools check again. A card names at most `MAX_CHECKED_ADDS` (50) distinct ids in `adds`; one
with more is refused unchecked. An id that exists may still not be the dataset its label names: an option for a census
grid once added the user's own export of stops. So the card's result names each option's datasets by the titles those lookups
found (`AskShown.adds`), and the model sees a wrong id before the user picks it. An option whose label names a catalog
dataset the answer found (its title, or a part of the title that is a name of its own, `asks.label_names`) while a pick
of it lets no tool add one is refused with that dataset's id (`asks.unadded_dataset`): such options left the next
answer without the user's consent to add the data, and a second card asked only for that. The match is narrow, so an
ordinary choice ("Bezirke", "ÖV-Güteklassen") beside a dataset of such words passes; an option whose value is a
layer of the project or the dataset's own id needs no `adds`. Two more refusals in `tools/ask.py` saved a second card
for the data: a question that offers data a workflow reads beside a map service or a raster (`_maps_beside_data`), and
an option that picks another project's layer by its id (`_layer_of_another_project`; no tool uses it in the open
project), which names the dataset to put in `adds` instead. An id the model then passes to another tool is streamed
with that call, as any argument is. The card is not on `/mcp`: its clients cannot show one.

**Write tools.** Next to read tools and proposals there is a third risk class, `write` (`ToolSpec.risk` in
`tools/runtime.py`): tools that create a workflow in the open project, run one, change one or add a dataset to it,
and on the Map page tools that change a layer's style or the map. They create, a run replaces its workflow's previous
results, `workflow_update` changes a workflow (Changing workflows, below), and `style_update` and `map_update` change
styles and the map (Changing styles and the map, below), where a layer is removed only after the user picked that in a
card; nothing else changes or deletes what exists. The workflow tools belong to the workflows pack
(`tools/workflows.py`, the runs in `tools/workflow_runs.py`, the edits in `tools/workflow_edits.py`), which is offered
on the Map and Workflows pages only; the style and map tools (`tools/styles.py`, `tools/map_edits.py`) are offered on
the Map page only. None of them is on `/mcp`. Every write goes
into the project of the page: no write tool takes a project id, so text inside a dataset, a template or a tool
description cannot make the assistant write into another project. The user's rights apply, since every call carries
their token: a viewer is told they can view the project but not create or change workflows or add datasets in it, and the
instructions tell the model not to try again (core answers 401 for missing rights as well as 403). So a tool says the
sign-in expired only when the request's token is missing or past its `exp` (`http.sign_in_expired`); any other 401 from
core means no access. A write called again with the same arguments anywhere in the conversation returns its first
result, a repeatable write (`ToolSpec.repeatable`) only within one answer: `workflow_run` repeated in an answer returns
that answer's first summary and runs again in a later answer, where "run it again" asks for a new run. Each answer
starts with the conversation's earlier results of the other writes (`toolset.earlier_writes`, from the stored parts,
which also keep the calls of an answer cancelled afterwards), and writes run one at a time, so an identical twin in the
same response finds the first one's result. A retry or a "try again" with the same arguments thus never creates a second
workflow (a changed draft is a new call); only a write that returned counts, so one that failed can be tried again. The
audit row of a write keeps what it created (the `created` column of `assistant.tool_call`, from the result's
`created()`), and that of an edit what takes it back (`undo`); if reading either fails, it is logged and the call still
answers, since what was written exists. A dataset
the model chooses, a catalog dataset (`project_add_catalog_layer`) or one of the user's own (`project_add_dataset`, with
the id `core_find` gives), is added only when the user picked it in a card: `dataset_picked` in `tools/workflows.py`
reads the stored cards and answers (`asks.recent_picked_ids`), never the model's words, and a typed reply is no pick. A
pick counts when the option's `value` or `adds` names the dataset or a bundle it belongs to. A picked catalog bundle of
more than `tools.workflows.MAX_BUNDLE_ADD` datasets is not added whole: the refusal lists its members to add one by one,
each covered by the bundle's pick (a land use bundle once showed 21 layers, of which the question used two). The user's own dataset is
read with their sign-in before it is added, so only a dataset they can read reaches the project. A catalog id can be a
UUID like a user's dataset's, and models gave one to the other's tool (and a dataset of the user's to
`catalog_get_record`): when an add or that read fails, the other service is asked whether it knows the id (core only for
a UUID), and the error names the tool that takes it. The lookup runs only on that failure, so an add that works costs no
second call. The datasets a workflow template ships come with the template instead (Templates, below). Consent is only
as good as the card's labels: the model writes them and the option values stay hidden, so the user agrees to what a
label and its description say; a pick adds one dataset to the page's project, where it is visible and can be removed.

**Running workflows.** `workflow_run` runs a workflow of the open project through processes'
`POST /workflows/{id}/execute`, as the Run button does, and waits for it inside the tool call: no model call is made
while it waits, and the run's progress goes out as a `workflow-run` data part (one per job, replaced as it changes, sent
again after `HEARTBEAT_SECONDS` without a change, `tools/workflow_runs.py`). A run replaces the workflow's previous
results, so it starts without asking only for a workflow this conversation created and whose latest run, if any, this
conversation started (`run_permission` in `workflows/runs.py`, read from the
conversation's stored parts); any other run needs the user's pick of Run in a card, one pick per run, and the refusal
names the condition that failed, so the card says what a run does. The exports of a workflow the assistant builds
overwrite on a later run (`overwritePrevious`): a second run, after a step was added, replaces the layers the first
saved instead of adding copies, and while the latest run is the conversation's own it replaces only what its runs saved. Asked to run such a workflow, the assistant shows
the Run card first, also when the workflow shows issues that stop a run, and never offers a correction in its place,
changes it or replaces it unless the user asks in their own words (build-a-workflow skill, `workflow_get`'s note): an
edit there saves over the user's workflow, and a refused run's issues are what the answer reports. A workflow with a dataset step without a layer is
not started: processes refuses such a run anyway, and the refusal names the steps whose layer the user chooses first.
A run processes refuses and a wait on a run already going use up the pick as well. A run already going is waited for, never started twice. The answer keeps one clock:
`ASSISTANT_RUN_MAX_SECONDS`, which a waiting run moves to `ASSISTANT_RUN_WAIT_MAX_SECONDS` from the answer's start
(`clock.AnswerClock`); a run is not started when the answer has too little time left to wait for its first status, and
when the wait has to end first, the run goes on and `workflow_last_run` reads it later. Stopping the answer cancels the
run it started, never one it only waited for; a Stop while the start request is still on its way cannot, since the
job's id comes only with processes' answer. A shutdown of the service, or a run that lost its lease to the sweeper and
is ended here for it, ends the answer, not the run (`ToolEnv.stopping`): the job goes on, and `workflow_last_run` reads
it in the next answer. Once the run has started, a read does not fail the call, since a failed call may be tried
again and that would start the workflow again: a status read that fails because processes is briefly unavailable is read
again while the answer has time, any other failed read ends the wait with the run as still going, and a saved layer's
fields are read best effort. They list the fields the run added first (joined fields and the steps' result names), since
a join adds its fields last and the list stops at `MAX_SAVED_FIELDS`. A succeeded run is also checked for plausibility
(`workflows/result_checks.py`): from the rows of its steps and saved layers and one histogram bin per numeric field the
run added (rows, missing values, range; at most `CHECKED_FIELDS` per layer), an empty result or step, a field without
values, a share outside 0 to 100 %, a negative count or every row at one value goes back as `checks`, and the note asks
the answer to name each instead of reporting the doubted number as fact. The permission and the wait for a run already
going read processes' job list, which holds the user's jobs of the last three days, at most 100 of them: the permission
does not see a run of the user's older than that, and an active run whose workflow the list does not name (processes
leaves out the inputs of a job it could not read) stops a start, since it may be this workflow's. The summary of a
failed or cancelled run names the failing step and its error and marks each step the run reports nothing for as
`unknown`, which may have finished: processes attaches the steps' results to a successful run only and their statuses
while it runs. Each tool step lists the settings the run was sent, its variables resolved (`step_settings` in
`workflows/runs.py`), so the answer states the method as it ran (time window, mode, limits): the nodes and variables
processes keeps with the job, since the toolbox runs with other variable values than the stored ones and the editor with
its unsaved nodes, and the stored config for what the job lacks. Plain values are listed as they are, statistics as
`sum(field)` and opportunities by name and `max_cost`; ids, filters, geometries, SQL text (its literals can hold data
values) and the names of result layers are left out, before the cap counts. Besides the settings it was sent, each tool
step lists the settings it left out at the tool's default (`step_defaults`): the assistant's drafts hold only what the
model wrote, so a run at the defaults would otherwise state no time window. They come from the tool's process
description, read once per tool and cached, and a description that cannot be read leaves them out. A default is listed
only when the editor shows its setting for the step's values (`goatlib.workflows.visibility`, advanced settings counted
as shown, since they apply all the same) and the tool applies that very value: a setting whose form value follows other
settings (`default_from`, `default_by_field`, ...) is left out, since tools resolve those themselves and the static
default is not always what runs: a catchment's limit follows its mode, and a travel cost matrix's street limit
(`max_cost`) left out is unbounded, not the form's value. `project_group_statistics` reads results per group, or one row
for the whole filtered layer without `group_by`, through processes' `aggregation-stats`, the statistics behind the
dashboard charts; with `share_of` it reads the other layer's statistic too, with a filter of its own (residents in a
catchment over all residents: the denominator needs another filter than the numerator), and divides each row's value by
the other layer's for the same group, or by its total, in this service, so shares and totals in an answer never come
from the model's arithmetic, and its note says how many groups have no share and why. The rows stop at 100 groups, but
the denominator is read with up to `DENOMINATOR_GROUPS`, since a row's group may come anywhere in the other layer's
list. Rows ranked by share (`order_by`) are sorted here once the shares exist, and the first layer is then read with up
to `DENOMINATOR_GROUPS` groups too: processes sorts by value, so a small group with the highest share (all of its few
residents in reach) comes last in its order, where a model reading a long list misses it. A filtered numerator has no
row for a group with no features in it (no resident in reach), so a ranked count or sum gets a row of 0 for each group
the denominator lists: the lowest shares would miss them otherwise. A denominator from another layer gets a note: if the
layers come from different sources, check that both count the same population (source and year). A join names the
fields it adds `join_<name>`, and models often leave the prefix out, so the statistics tools and the count's filter read
`join_x` for a field `x` the layer lacks and say so in the result's note. The name is resolved before anything else, so
`join_x` is checked exactly as when the model names it.

**Building a workflow.** The model is shown only the tools of the user's toolbox (`offered` in
`tools/workflow_tools.py`: `GET /processes` for the user, without the tools hidden from the toolbox, such as custom
SQL), and the check and the create refuse a draft naming any other tool: processes describes, checks and runs every
tool it knows, the hidden ones and beta tools for a user outside the beta included. The model writes one draft for
the whole workflow. A pure function turns the draft into the editor's config (`to_config` in `workflows/draft.py`:
ids derived from the draft's and a salt, the editor's handles and dataset filter format, a layout and a stored
viewport, since the editor opens a workflow at its stored view), so the check, the create and the editor read the
same config. Every call converts the draft once with a fresh salt: the create saves the config it has just checked,
and two workflows made from one draft share no node id, which goatlib finds an export's result layer by. A draft's
notes (at most 5) become the editor's note nodes (`textAnnotation`), placed above the steps they explain, which the
runner and the check skip: the model writes plain text, escaped into the editor's HTML, so no markup of its own
reaches the canvas. More than one note gets a warning (`note_issues`), not an error, since only the user can ask for
more; an over-long note is refused with the words to shorten it by, so the model never asks the user about a note.
The check is
the editor's own (`POST /workflows/check` on processes) plus the assistant's check of filter fields
(`filter_field_issues` in `workflows/issues.py`, which does not judge a layer geoapi lists no fields for yet, such as
a catalog dataset just added), a warning for catchments split by budget where one with bands would do
(`band_issues`), a warning for a dataset step whose `filter.area` lies mostly outside the layers it is combined with
and does not hold most of them either (`area_issues`: bounding boxes of the regions and of the layers' extents core
lists, never judged while one of those extents is unknown), and an error for a catchment whose dataset steps give more start points than one run takes and
for a travel cost matrix with more origin and destination pairs than one run takes (`starting_point_issues`,
`matrix_pair_issues`: each dataset step's layer counted once with its filter through processes' `feature-count`,
against the limits in goatlib's `tools/limits.py`), which the run would otherwise fail on only once it reaches that
step. The count follows merge and centroid steps, whose rows are their inputs' together, and stops at any other
step, whose rows only its run knows; a sum with a count that could not be read is left out rather than reported low.
The check's issues come back in the draft's ids, the message of a one-step issue starting with the step's name
(`draft_issues`). It needs the user's toolbox and the tools' process descriptions, for the steps'
titles, the layer inputs and the field settings: without them a draft is unchecked and `workflow_create` refuses.
Each setting reaches the model with what it means, its description and the tool's example where it gives one
(`workflows/tool_info.py`): a name and a type do not tell a band edge from the width of a band.
Processes' 400 or 422 on a draft goes back to the model as an error to fix; only when processes cannot be reached or
fails is a draft left unchecked.
A workflow the assistant creates (`workflow_create`, `workflow_create_from_template`) gets a fixed description in the
interface language that says so (`created_description`), with a template's own description after it: the
workflow list shows which workflows an AI built, in GOAT's words, whatever the model writes.
The model can tell a dataset that covers far more than the place asked about, which then gets an area filter:
`project_get_layers` gives each layer's extent, rounded, and, for a catalog dataset, the feature count its copy
recorded (core keeps no count for other layers, and counting each layer on every call would read whole tables). A
heatmap whose destinations exceed what it takes is processes' `too_many_destinations`, which blocks the create like
any other error, unless an If step may skip the heatmap: then it is a warning, which blocks nothing. A template's
inputs are bound without a filter, so the skill binds them only to layers that fit the place and drafts the workflow
with an area filter otherwise; the check of the template's workflow (Templates, below) catches such a binding only
where it would stop a run.
Only readable layers of the page's project reach processes, as for the project tools: a locked layer is refused
before anything is sent, and a tool step's settings may not name one of its layer inputs, because layers reach tools
only through connections and a layer set as a setting would pass by the step's `layer`, the connections and the
refusal of a locked layer. That rule needs the descriptions too, and a draft without them is never created (`prepare`
and `check` in `tools/workflows.py`). A workflow is created only when every issue that would stop a run is one the
user resolves by choosing the layers of the steps left open, on such a step or a step downstream of it: no layer
chosen, a required field setting whose layer is still to be chosen, or a setting the tool rejects where it reads such
a layer (the input itself, a field setting or a list whose items read it, the settings of an opportunity on that
handle, and the opportunities as a whole while every connected one reads such a layer, since processes then cannot
say which one an error belongs to). A rejection of such a step as a whole, naming no setting, stays open too,
whatever its cause, since the check does not name one. Everything else blocks, a rejected setting that reads no such
layer among them (`split_issues`, fed by `layer_settings`). The create also answers with the assistant's own warnings
(bands, notes, areas), apart from the issues left open, since a model may create a draft without checking it first and would
not hear them otherwise. Creating starts no run: `workflow_run` does (Running workflows, above), or the user with Run.

**Changing workflows.** `workflow_get` shows the model a stored workflow by its node ids, and `workflow_update` changes
it with step-level operations (`workflows/edits.py`, applied by `goatlib.workflows.ops`), not with a whole new config, so
the model cannot drop or garble what it did not mean to touch; an added step is built by the draft converter, so an edit
writes what a create writes. A workflow the conversation created from a draft can also be named by the draft's step and
note ids, which the model knows from writing the draft: its node ids carry the create's own salt and cannot be derived
again, so the create returns the map (`step_ids`) and `ConversationRuns` keeps it, read back from the stored create
results in later answers. A create's rules hold for an edit, and the stored config is checked together with the
edited one: only a blocking issue the edit adds refuses it (issues are compared by code, steps and field, never the
message), so a workflow with an unrelated error stays editable. The save goes through core's PUT on the revision the
edit read (`base_revision`), so no edit silently overwrites another; a damaged stored config is refused, never repaired
by a guess. Edits are direct, with no card, because the dock's Undo takes them back (`undo.py`, which takes back an
answer's style and map changes too: Changing styles and the map, below): the call's audit row
keeps the config before the edit and both revisions, outside what the model reads, and Undo writes that config back
under the user's own sign-in, so core decides whether they may still change the workflow. It saves once per workflow,
the oldest content on the newest revision, since saving edit by edit would conflict with itself, and it asks before it
writes over a save made between or after the answer's edits. Its mark (under way, undone) lives in those audit rows
rather than a column of its own. Whether the dock offers an answer's Undo comes from those rows by the route's own
rule (`undo.undoable`, sent as the message's `undoable` and at the end of its stream), so a write whose call a Stop or
the time limit ended, which no finished step names, can still be taken back. An edit makes the answer's earlier reads of workflows stale, so a later read runs
again (`ToolSpec.invalidates`), and an earlier edit of the same workflow sent again after it is a new edit, not a
repeat (`ToolSpec.same`): an answer that sets a value, changes it and then sends the first edit again makes all three
changes.

**Changing styles and the map.** On the Map page `style_update` changes a layer's style and `map_update` the map
itself: which layers show, their names, order, groups and filters, the basemap, the 3D scene and the view. The
`style-a-map` skill says how to use them (Skills, below). A style is changed with operations, not with a whole new
document, for the reason a workflow is: the model cannot drop or garble what it did not mean to touch. goatlib applies
them in process (`goatlib.style.edit`); a whole document is taken only where the user wants a whole style, a new named
style written from scratch or a style replaced whole, which needs the user's pick in a card. Before anything is saved,
core's check route judges the edited document, and only an error the change adds, or one at a path the call itself
wrote, refuses it (issues are compared by code and path), so a style with an old error stays editable, as a workflow
does. The style the layer draws is edited in place, whatever the size of the change, and Undo is the way back: a new
named style per change, or variants and a card, left the user to pick a style where they had asked for one change. A new named style, or two or three variants to pick from, is made only when the user
asks for one in words, and the tool checks that, not only the instructions: `new_style.asked` must quote words the user
typed in this conversation (`ToolEnv.typed`, compared on letters and digits only), because a model that had not loaded
the skill answered "improve this" with two new styles and a card. Core creates a style only as a copy of another (a
name and the style to copy), so a new style is created as a copy of the active one and the edited document is then
saved on its first revision. One call can reach core several times (create, save, rename, make active), and once a
write landed the call returns whatever fails after it, with `incomplete` saying what did not happen. Every write tool
also hands its undo record to `ToolEnv.landed` as soon as its first write landed, and the runtime writes that record
into the audit row when the call ends without a result (a Stop, the answer's clock, any exception), so a change that
landed never loses its Undo. No result carries a style document; the web reads a changed style again
by id when it sees the tool's part, as it does for a workflow. A result carries the legend numbers of the
classifications the change touched instead, counted by processes with the requests the web's legend makes, under the
layer's saved filter (`styles/legend.py`): they are the class counts, so the model judges a lopsided split without a
count of its own. For the same reason `project_field_statistics` takes the style's method names and answers how many
features have a value and how many have none: models counted empty values and classes one `project_count_features` call
at a time, each a step the answer is charged for, and the tool refused a style's method name such as `natural_breaks`,
which failed the statistics step (`std_dev` is sent as the endpoint's `standard_deviation`, since processes reads a
name it does not know as quantile). The project read tools apply a layer's saved filter only with `as_drawn`, which sends
`query.cql` as core stores it (the rows and the area that are on, as the map draws them): the server classes a computed
method over the whole dataset, so a filtered layer's legend came back lopsided, and an area cannot be written in the
tools' own `filter`. With the statistics as drawn the skill writes the breaks as manual classes. Nothing here needs DuckDB, numpy or shapely, which the production image does not have
(`tests/test_production_imports.py`): the check goes through core, computed classes come back in the stored document,
counts come from processes, and only the evals' stand-ins use `goatlib.style.data`.
`map_update` plans every operation of a call on one read of the map before its first write, so an operation that does
not fit refuses the call with nothing written; after that the writes stop at the first one core refuses, and the
result lists what was applied and what failed. A removed layer is the one change Undo cannot bring back, since core
deletes it with its styles, so `remove_layer` runs only after the user picked the removal in a card, read from the
stored conversation (`asks.consented`), never from the model's words. The pick counts only within the chain of card
answers since the user's last typed message and only without text of the user's own on that question, and `ask_user`
offers such a value (`remove_layer:`, `replace_style:`) only as a tool of the same answer named it, on one option of
a single-select question beside one that keeps the layer or the style (`asks.consent_problem`), and only that option
picked alone counts: a card whose every option carried the value, or
a pick from an earlier request, allowed a removal the user never chose. A call without that pick is no failure: it
writes nothing, also not its other operations, and answers `confirm` with what goes with the layer (its styles and its
filter) and where it is still used (dashboard widgets, workflows, print layouts, custom basemaps: `maps/uses.py`), so
the card can say so. A removal loads no skill, so the map page's note says to call the tool before asking: a model that
asked with a value of its own first had the right card refused as a repeat. A card that offers a value a `confirm` of
the same answer named, and no answered card of the current chain offered, is therefore no repeat
(`asks.repeated_question`), so a user who kept the layer earlier and asks again later gets the card again. As a refusal it showed the user a failed step before any question; the dock labels this step as
a check of what the removal affects instead. Filter rows are read and written as the Filter tab does it
(`goatlib.filter.rows`), and an area (the filter operation's `area`, beside its rows) is built from regions, features of another polygon layer or the
current view exactly as the tab builds it (`goatlib.filter.areas`, held to the web's code by a shared fixture), so the
tab shows and edits what the assistant wrote; what an operation does not touch (switched-off and custom rows, the notes)
is written back as stored. The outlines come from where the tab reads them (`maps/area_sources.py`): a region's from the
catalog, another layer's features from geoapi as far as that layer's saved filter shows them, the view from the page
context. An outline over the filter's limits (its points, and the length of a map request, which a large region
reaches first) is simplified to fit, several outlines of one call sharing the room, and the result says which were
simplified. The simplification is pure Python, since the production image has no shapely, and its cost grows faster
than an outline's positions: a very detailed outline is thinned first (`THIN_ABOVE` in `maps/filter_area.py`), and a
plan that builds an area runs off the event loop, so other answers keep streaming. The assistant draws no shape and
switches no row or area on or off; those stay the tab's. As in the tab, an `area` with `add` keeps a switched-off area
switched off, and an area that replaces one (without `add`) is switched on, which the result says. The view is not saved by the tool: it is the user's own (core
keeps a view per user), so the result hands the page one target, the page moves its map and stores the view as when
the user moves it, and a call that only sets a view reaches no core route, which lets a viewer have it too. Undo leaves
the view alone; the dock offers a way back to the previous view instead.
Undo reads three kinds of records from the audit rows (`tool_call.undo`). For an edited or replaced style
(`undo_styles.py`) it saves the oldest document of the answer on the newest revision the answer left; core merges that
save, so the answer's paths go back and a person's later saves on other paths stay. A style saved since the answer, or
between two of its edits, is asked about first, since a save on the same path would be written over, and once core no
longer keeps the answer's revision, Undo anyway restores the whole document. A created style is deleted after the
layer draws the style it drew before again. Core keeps no revisions of the map, so a map change records the state
before and the state written, and Undo compares them with what the map holds now (`undo_map.py`): it writes the state
before where the map still holds what the answer wrote, asks first where a person changed it since, and creates a
removed group again under a new id. A removed layer is recorded only so that the Undo can say it does not come back;
the view has no record.
A typed "undo that" runs the same Undo: `undo_changes` (`tools/undo.py`) calls `undo_run` for the newest earlier answer
whose Undo can still act, so core decides under the user's sign-in as for the button and that answer reads Undone
afterwards. A model that reversed the change by hand with the other write tools could get it wrong and would leave the
button offering to undo a change that is already gone. What was changed since is written over only after the user
picked that in a card (`undo_anyway:<run>`, a consent value like a removal's).

**Templates.** `workflow_find_templates` searches the whole query and also its longer words (`MAX_SEARCH_WORDS` and
`MIN_SEARCH_WORD_CHARS` in `tools/workflows.py`), because core matches the whole query as one piece of a template's
name or description (`ILIKE`, no categories, no stemming, in the language the author wrote). Template texts are often
German while the user and the model write English, and a user can use only a few workflow templates, so when no search
finds one, the tool lists the workflow templates the user can use instead (`MAX_LISTED_TEMPLATES`, most recently
changed first, with a note saying whether these are all of them) and the model judges the fit from their names and
descriptions. When the searches find fewer than that, the other usable templates come beside the hits
(`other_templates`, up to `MAX_LISTED_TEMPLATES` in all, without repeating a hit), since a word can match a template
that fits worse than one written in the other language; the list is read in the same round trip as the searches, and
when only it fails, the hits come alone. It searches once per answer (`ToolSpec.once_per_answer`): every later call in
the same answer, whatever its words, gets the first call's result with a note instead of asking core, and runs alone,
so a twin in the same response finds that result too. A rephrased query searches the same names and descriptions,
while each call takes one of the answer's look-ups; a repeat still takes one, since the run budget counts every call
let run. Before a write the template is read, and only a workflow template is used (core would put a
layout template into the project's layouts). A binding must name one of the template's input keys: core ignores an
unknown key, which would leave that input open, and the corrected call would make a second workflow. The workflow a
template makes is checked before it exists: core's `POST /template/{id}/use/preview` answers with the config the use
would write with the same bindings, writing nothing, because a template's frozen config is not readable by its viewers
and binding it here would copy core's rules. That config goes through the draft's check and create gate
(`_check_template`, `config_graph`): a step without a layer is open like a draft step left open, so an input left
unbound stays open, and any other error refuses the use with the issues and what to do instead (`_refusal`): bind
another layer or draft with an area filter when the issue is on a bound input's step or downstream of it, such as
`too_many_destinations` for a bound layer that is too large; use another template or a draft otherwise, since no
binding fixes the template's own issues, and also when processes refuses the config itself. An unbound input the
check does not name (processes checks nothing in a workflow without a tool step) is named from the preview's
unresolved inputs. A step that reads an empty copy's dataset is open too, and its `layer_not_readable` is dropped
(`_empty_copy_steps`): core shares no empty copy's dataset, so the user cannot read it until the copy job points the
steps at their copy. Core's preview clears the tool settings that name that dataset by an entry (the use points them
at the copy's new entry), so a tool step it feeds that is still `layer_not_readable` names another layer, and blocks.
Using a template also links the datasets it ships into the project, catalog datasets among them, without a card; the
result's notes list the layers it added by layer_project_id and say when copies of its datasets are still being made.
Template text from other users is clipped before it reaches the model, step names and the check's messages about its
workflow included.

**Skills.** Built-in skills are instructions in the Agent Skills format: a folder per skill under `skills/` with a
`SKILL.md` (front matter with `name` and `description`, then the instructions) and Markdown reference files next to
it. Nothing in a skill is executed. All of them are read at import (`skills/__init__.py`), so a malformed skill stops
the service at startup naming its file; the instructions list each skill in one line after the fixed prompt (in the
cached prefix, `prompt.static_instructions`), and `skills_load` serves only what was read: a file name is looked up
among those files, never opened as a path. A loaded skill stays whole in the conversation's history
(`history.KEPT_TOOLS`), so it is not loaded again each turn. A model still asks again (a real run loaded
`build-a-workflow`, about 10,000 tokens, eight times in one answer), so a `skills_load` of a skill or reference file whose
text the model's messages hold already returns a short note, not the text. The check reads the messages the model gets
(`ToolEnv.history`, after the history processing), not the stored rows: an answer that was cancelled or failed keeps no
skill text in the model's history, so a load after it returns the text again. The tool's `reruns` flag keeps the
toolset from answering a repeat with the first result; a new result changes no earlier message, so the cached prefix
stays. The first skill, `build-a-workflow`, carries GOAT's
common chains in one reference file per kind of question (heatmaps, catchment areas, public transport service, joins
and distances), and its `SKILL.md` says which file a question needs: every file loaded stays in the history and is
sent again with every later call, so a conversation loads only the one it uses. Its tests
(`tests/test_build_a_workflow_skill.py`) check that every assistant tool it names exists, that each recipe sits in
exactly one file, and that its example drafts use only tools, inputs, settings and choices found in process
descriptions captured from processes (`tests/fixtures/process_descriptions.json`). The second, `style-a-map`, is
loaded before the model styles a layer or changes a layer's filter (the Map page's instructions name it): its
`SKILL.md` holds the compose step, the forms, palettes, classes and the core of the map operations, with a reference file each for the house
style (`house-style.md`: compose the map, defaults by layer role, points and icons, colour blind readers, legends), for options a
map needs less often (`options.md`), for filters, groups, the view and variants (`map.md`), for rasters, for
looks that could mean an analysis and for popups beyond a list of fields. The house style check (`styles/house.py`, goatlib's
`house_check`) adds its issues to `style_get` and `style_update`; the colour blind note and the notes about the rest of the map, the measure
and the legend heading come once per layer and answer (`styles/house.ONCE`).
`set_view` is sent once: a view equal to the answer's last one is skipped (`ToolEnv.views`). After a move or a shown layer,
`map_update` names what a fill now hides or mixes with (`map_edits.covering_notes`): no style call may come after it to say so. Hiding a layer is map state, so it works
for a layer the user cannot read too, and a refused write never tells the user to ask the owner for edit rights. Its tests (`tests/test_style_a_map_skill.py`)
apply every example's operations with goatlib, validate every example document, check every palette, icon and tool it
names, and keep `SKILL.md` within 23,750 bytes (the rest is in the reference files), since a loaded skill is resent with every later call.

A page can offer some of its tools only once the conversation loaded a skill (`tools/registry.SKILL_TOOLS`): every
call sends the definitions of every tool it offers, and when a call misses the provider's cache they count in full
against the answer's budget. On the Map page the tools that build, check, change and run workflows come with
`build-a-workflow`, about a quarter of that page's definitions, which a conversation about styling never calls. The
reads of workflows stay, since they answer questions without building anything. Until the skill is loaded the call
leaves those tools out (`agent.SkillTools`), and the page note says they come with it; the call after `skills_load`
offers them, in the same answer or a later one (`ToolEnv.skills`). They follow the other tools
(`registry.offered_tools`), so the definitions before them stay as they were. The call after the load still misses
the cache once. Its request is marked (`budget.TOOLS_ADDED_KEY`), and the budget plans the calls after it at the input
it wrote to the cache: an answer whose first call also read nothing (a cache that expired between messages) would
otherwise see two misses in a row, take them as a provider without a cache, and stop looking things up right after
loading the skill. The run's tool
manager keeps them, so a model that names one anyway is told which skill to load (`toolset.skill_first`) rather than
that the tool is unknown. Where the skills are not known (over `/mcp`, which lists its own tools) nothing is left
out, and the Workflows page offers its workflow tools from the start. The style tools (`style_get`, `style_update`,
`style_catalog`) come with `style-a-map` the same way, a sixth of the Map page's definitions: `style_update` had
asked for the skill in a note before, and answers without styling sent them for nothing; `map_update` stays, since
showing, hiding and framing layers need no skill. The tools that load data (below) come with `load-data` on the Map
and Workflows pages. So the cap of tools a page counts what a request offers before any skill is loaded: 40, and 48
on the Map page with every skill's tools (Elias, 09.12.2026; `test_tool_registry`).

**Loading data.** `project_fetch_features` loads OpenStreetMap or Overture features of one kind for a region (the
catalog's boundary of a nuts_id) or the map view into the open project, filtered by tags or, for Overture, by the
type's attributes (`goatlib.io.fetch.mirror.overture.OVERTURE_FIELDS`); `project_fetch_pt_network` cuts GOAT's
public transport network to such an area as a GTFS bundle in the project's folder (`tools/fetch.py`). Both run the
processes jobs the Add layer dialog runs (`fetch_data`, `fetch_pt_network`) and wait for them like
`project_create_layer`. Both write, so each first answers what it would load and the card value that allows it
(`fetch_data:` or `fetch_pt_network:` and a digest of the call's arguments, in `asks.CONSENT_PREFIXES`): only the
user's pick of that value lets the same call run, so a pick allows the load the card described and no other. A
feature load is counted first (`mirror-values` with `size_only`), so the card states how many features it brings and
a load far over a job's cap is refused before anyone is asked. The skill `load-data` holds the tags for common
requests and when to offer a load rather than a catalog dataset.

**A look at the map.** `map_screenshot` lets the model see the map as the user does, to check a composed map before
it answers (`tools/screenshot.py`). Only the page draws the map, so the run asks the open map page for a picture: a
`data-map-snapshot` part naming the request, which the dock answers by taking the map's canvas in the frame it is
drawn (a JPEG of at most 1280 pixels) and posting it to `POST /conversations/{id}/runs/{run_id}/snapshots/{request_id}`
(only the owner's running answer; a JPEG or PNG of at most 4 MiB, or `unavailable` when the map is not drawn). The
route hands it to the run waiting for it (`RunManager.deliver_snapshot`), on another replica over the control channel
that carries a Stop; the run waits 15 s at most. The answer's model then looks at the picture in a call of its own
(`documents.ocr.look`, counted with the answer's OCR), and the tool returns only what it saw, as text: no image goes
into the conversation's history or is stored anywhere. One per answer; it takes about two seconds.

**Attached files.** A user can attach PDFs and images (PNG, JPEG, WebP, GIF) to a conversation
(`POST /conversations/{id}/documents`, up to 50 MiB and 10 files a conversation; `assistant.documents`). The type is
told by the file's first bytes, never by its name or the type the upload claims (`documents.attach.sniff`). A PDF
with more than 2,000 pages is refused rather than stored cut off, which neither the user nor the model would be told.
The chat shows an attached image (a pasted screenshot too) as a picture: `GET .../documents/{document_id}/image`
returns it as stored to the conversation's owner, and nothing for a PDF.
An attached file is a scratch file of its conversation, kept in the assistant's own table (`assistant.document`,
bytes and page texts) and not in My Content: a PDF someone asked one question about should not fill a shared folder,
and a Bauantrag should not land in one by accident. A file meant to stay goes into a folder's Documents in core. The
file is deleted with its conversation and by the run sweeper after 30 days unread (`documents.attach.RETENTION`).
The route reads the upload's body itself rather than letting FastAPI parse it first, which would write a body of any
size to disk before anything is checked: the caller, the conversation and its count of files come first, then one of
a few slots (`routers.documents.UPLOAD_SLOTS`, so uploads waiting for one hold none of their file), and the body is
read only up to 50 MiB and its multipart framing, refused as `document_too_large` once it grows past that whatever
its Content-Length says.

A PDF's text is read when it is attached, page by page, with PDFium (`pypdfium2`: pypdf gives up on the CAD plan
sheets of a Bebauungsplan, PyMuPDF is AGPL), and each page lists what of it is scanned: a page that is a scan (little
text, an image), and on a page with text the images that look like scanned text (large, mostly white, dark letters,
little colour). A plan sheet often has its textual clauses pasted in that way next to the drawing's own text. An
image whose stored pixels are one plain tone keeps what it shows in its soft mask (some reports export a table as
black pixels with the letters as their opacity), so it is judged and read as drawn on the page. Only images large
enough to hold text are decoded, at most `documents.pdf.MAX_IMAGE_CHECKS` a file: a logo on every page does not use
them up before a table on page 47. An image is not listed when the page's text already lies over it, as much as a page of text holds for its size
(`documents.pdf.TEXT_OVER_IMAGE_MIN_PER_CM2`): a searchable PDF lays the text OCR read over each scan, which would
otherwise be read again; a footer added over a scan is too little to count. The
scans are read by OCR only when an answer opens the page with `document_read` (`documents.attach.read_scans_of`), as
Claude reads a PDF with the message rather than at upload: attaching takes a second or two, a scan nobody reads costs
nothing, and reading is part of an answer, so it is charged with the answer's steps and its tokens are a usage row of
the answer's own (purpose `ocr`). Each scan is transcribed by the answer's model in a call of its own
(`RunManager._scan_reader`, `documents.ocr`), at most 10 a read and four at a time, with reasoning off (copying text
needs none, and it makes a page several times slower; a provider refusing the setting gets the call again without
it), tables as Markdown. The text read is stored with the page, so a scan is read once; the text from an image
follows the page's own under a label, and a scan that could not be read stays listed and is tried again by the next
read. No image ever enters a conversation's stored history. Until a page is read, the outline and a search see only
its text, and the tool names the pages with scanned text not read yet. Without a model at hand
(`ToolEnv.read_scans`) scanned text stays unread. A message names the files attached with it
(`RunMessage.documents`, shown as `data-documents` chips under it); the run's note lists every file of the
conversation with its id, pages and pages with scanned text, and `document_read` reads them: the outline (each
page's first line), the pages holding some words (`documents.search`, matched inside words, since German joins them,
without embeddings), or pages by number, at most 10 pages and 40,000 characters a call. A read cut inside a page says which pages and
which `offset` (characters of the first page to skip) read on from there, so a page longer than one read is read to
its end. The tool is offered only in
a conversation with files (`ToolSpec.only_with_documents`), so it costs the others nothing and does not count toward
the cap of tools a page. Document text is data like any tool result; an earlier answer's reads go to the model
shortened (`history`).

**Attached images.** An image is a file of one page that is all scan: the answer's model reads it when
`document_read` opens it, by the same call that reads a PDF's scans (two or three sentences on what it shows, then
its text), once, and what it wrote is stored as the page's text. So an image costs nothing until an answer needs it,
works with any model that reads a PDF's scans, and never enters the conversation's history as an image. What is
stored is never the upload but a normalized copy, made once when the image is attached (`documents.images`; the
rules are the DeepSeek Harness's, which follow what the model providers take): at most 64 million pixels and 65,535
a side, checked on the image's header before anything is decoded (an image over that is refused as
`image_too_large`, so the user learns that a smaller export works); the camera's orientation applied; all metadata
dropped, a phone's GPS position among it, and the colour profile converted to sRGB; a transparent background made
white; scaled to at most 2048 x 2048 pixels in all (8192 on the long side) and stored as a JPEG under 4 MiB. An
animation keeps its first frame. Memory is what limits this, since the decoder holds four bytes a pixel: the image is
scaled first and everything else is done to the small one, and a JPEG is decoded at a fraction of its size where
that is enough.

**The sandbox for attached files.** PDFium and Pillow are large C libraries reading files anyone can upload, and the
service holds what an attacker wants: the database credentials, the model keys, the tokens of the users of running
answers. So no file is read in the service, which never even loads the two libraries
(`tests/test_production_imports.py`). Every read, of a PDF's pages, of its scans as images or of an image to
normalize, starts a fresh child process (`documents.sandbox`, `documents.sandbox_worker`) that:

- gets an environment of two variables, none of the service's, and is started with `python -I`, so nothing of the
  service's settings reaches it;
- loads its libraries and then locks itself in, before it reads a byte of the file: resource limits (768 MB of
  memory on top of what the libraries took, 90 s of CPU, no file written, few open files); Landlock, so that it reads
  only the Python and library folders, writes nowhere and opens no TCP connection; and a seccomp filter that refuses
  sockets of any kind, new processes, threads and programs, signals to and debugging of other processes, mounts and
  namespaces, with `EPERM`, and kills a call from another architecture;
- gets the file on stdin after a one-line JSON header and answers with JSON on stdout, never pickle: the service
  checks the answer like any untrusted input (page numbers, base64, that a scan is a PNG and a normalized image a
  JPEG of a sane size, text the database takes), reads no more of it than an answer can be long, and kills a child
  that writes more or takes over 120 s.

At most two children run at once. A child's memory is the one limit the container has to have room for: where its
memory limit (cgroup v2) leaves less than two children's worth, a child gets its share of what is left, so a file
that needs more fails to be read instead of the container being killed with every answer running in it. What is
left counts the inactive file cache (`inactive_file` in `memory.stat`) as free, as container tooling counts a working
set: the kernel drops it when memory runs short, and a long-running container would otherwise seem full of it. The limits
of the Helm chart and the Compose bundle leave the room. Measured on the largest files taken: 480 MB for a 49 MB
planning report, 700 MB for an image of 64 million pixels with transparency, 140 MB for a plan sheet. The child costs
its start and the file's way through a pipe: about 0.2 s for a small file, 0.3 s on a 4.5 MB plan sheet (1.35 s read
in a process that has the library loaded, 1.65 s in a child).

Landlock needs Linux 5.13 and its network rules Linux 6.7, and the container runtime's seccomp profile must let the
three Landlock calls through (Docker's default does). On a kernel without Landlock, or where the runtime blocks it,
files are still read in the child, with its limits, its empty environment and the seccomp filter, but that child
could read the files the service can. The service says once in its log which it is, when the first file is read: a
warning naming what is missing, or at level INFO `Attached files are read in a sandbox: Landlock ABI 4, seccomp`
(shown where the logging setup of `OTEL_ENABLED` is on; without it only the warning shows). The seccomp filter
exists for x86_64 and aarch64.
This is a sandbox for our own code reading a hostile file, where an attacker first needs a bug in PDFium or Pillow.
It is not one for code someone else wrote, which runs what it likes on every call against the same kernel as the
service: that needs a kernel of its own (gVisor as the pod's runtime, or a micro VM) in pods without secrets and
without network.

**Lookup script.** A chain of reads costs a model round per step (search, read the record, check the fields), and each
result passes through the conversation. `lookup_script` lets the model write one Python script that runs the chain and
returns only what it prints (`tools/lookup_script.py`; the functions of its `goat` module and the tools they call are
the `FUNCTIONS` table there). Among them `goat.query` runs one read-only SQL SELECT over up to five project layers by
alias through processes' `preview-sql` (the dashboards' table widget, which allows one SELECT over the layers it
declares and checks the user's access to each): sums and counts by group in one call instead of one statistics call
per group. It is no tool of its own because the map page's tools are capped. It can read and nothing else: writes stay normal tool calls, because they need cards for
consent, undo records, dock steps and a permission check per call. The script is code the model wrote, possibly after
reading text a user or a dataset supplied, so it runs in nsjail (`lookup_sandbox.py`) with no network, a read-only file
system with a small tmpfs `/tmp`, no environment, no `/proc`, one CPU and limits on memory, CPU, file size and open
files. Its only way out is newline-delimited JSON on stdin and stdout: a bootstrap (`python -I -c`) reads the code,
keeps the real stdout for the protocol, collects `print` output in a buffer and sends each `goat` call as a line; the
service answers with the result or the refusal. Each call goes through `execute` like a direct one, so it carries the
user's sign-in, the page's permission check and its own `assistant.tool_call` row. Limits (module constants): 30
calls, 25 s wall clock (the jail is killed), capped output and line sizes; protocol garbage ends the run. A script
counts as one call in the run's budget and stages, however many reads it makes: those limits and the 8,000 characters
of output it returns hold it instead. The script
never runs without nsjail: the tool is offered only where `ASSISTANT_SANDBOX_NSJAIL` names an executable
(`ASSISTANT_SANDBOX_LIBRARY_PATH` for the binary's `LD_LIBRARY_PATH`, `ASSISTANT_SANDBOX_PYTHON` for the interpreter
inside the jail; `config.py`). nsjail separates by namespaces on the service's own kernel, so like the file sandbox
above it is not one for hostile code that has a kernel bug in hand; what the script can reach is what a signed-in
tool call already could.

**Address search.** `map.find_address` turns an address or place into coordinates through a geocoder: Pelias, the one
the geocoding step of workflows already uses, read from the same two settings (`GEOCODING_URL`,
`GEOCODING_AUTHORIZATION`), else Mapbox with the web app's place search token (`NEXT_PUBLIC_MAPBOX_TOKEN`;
`config.py`). The geocoder is the one service outside GOAT a tool may call: a fifth client in `tools.http`, sent its
own key (Pelias' Authorization header, Mapbox's `access_token`) and never the user's token. With neither the tool is
not offered (`ToolSpec.only_with_geocoder`), and where it is, it counts toward the cap of tools a page (see above).
On the map the view's centre ranks the hits. The tool only finds: showing a hit is `map.update`'s job (a `set_view`), so a
place found by address is shown like any other view. The Mapbox token the service sends must not be restricted to
the web app's URLs, since a request from the service carries no Referer; `ASSISTANT_MAPBOX_TOKEN` can hold one of its
own (`config.py`, `mapbox_token`).

**Creating layers.** `project.create_layer` makes a new layer in the open project from rows the model gives, as the
user asked: "put the five sites from the PDF on the map as points", or a table from a document's table. It is a write
tool on the map page only. The rows take the way of a user's upload, so the layer is made by
the code that makes every uploaded one, and one job makes it with its data: a failure leaves no empty layer behind,
which creating an empty layer and then adding features through geoapi would. The rows are checked first (declared
fields and their types, exactly one position each) and nothing is created when one does not fit. A point's position
is an address, geocoded by the tool (`tools.address.geocode`), or coordinates a tool returned; a line or polygon is a
GeoJSON geometry a tool returned. The model never types coordinates it guessed: a row whose address is not found is
left out and named in the result, and one found only as a street or town is named as approximate, with what the
geocoder found in two columns of its own. A hit is taken only as what was asked: Pelias rates another house number (where the
number is missing from its data it returns one on a street of that name, often in another town) or another place of
the same kind (another Kita) as exact, so a hit with another house number, or a place whose name lacks a word of the
name asked for, counts as not found (`tools.layers._not_what_was_asked`). A query the geocoder refuses as a bad request (`layers.REFUSED_QUERY`)
counts as not found; any other error (a wrong key, a rate limit, an outage) fails the tool, so an outage never reads
as addresses not found. Rows are placed by address only through Pelias: results of Mapbox's search may be shown but
not stored, and a layer stores them, so with Mapbox alone such rows are refused and nothing is created. The rows are written as Parquet with the declared column types by DuckDB,
in memory and without any extension (the same version that reads them in the import; pyarrow would add about
150 MB to the image, DuckDB 60 MB), the geometry as WKT text in a `geometry` column, which the import reads as WGS84
(it does not take GeoParquet's binary geometry). The file goes to storage through the URL core signs for an upload
(`datasets/request-upload`, which checks the organization's storage quota): the only request of a tool that leaves
GOAT's services, to a URL core gave and never the model (`tools.http.upload_presigned`, core's headers only, no
token). So the assistant must reach the storage's public endpoint (`S3_PUBLIC_ENDPOINT_URL`), as a browser does.
processes' `layer_import` imports it into the open project after checking the user may write there, and the layer's
description says GOAT AI made it and from which source. An import still running after two minutes is reported as
running, not failed, so the model does not start a second one.

**User docs.** Questions about GOAT itself (where a button is, how a feature works, whether GOAT can do something)
are answered from GOAT's user documentation, the docs site's own pages (`apps/docs`, English and German): asked such
questions, the assistant said it could not see the interface, after half a minute of unrelated tool calls. The pages
are read and cleaned to plain text at import (`assistant/user_docs`: numbered steps, tables, code and the interface
labels stay; screenshots, videos and layout markup go, which takes an interface page to about half its length), so they
are those of the running version and need no network. A source checkout reads them in `apps/docs`, so a dev stack and
the tests need no step of their own; the image has no `apps/docs`, so its Dockerfile copies both trees into the package
(`user_docs/pages`) before the wheel is built, the release's smoke check confirms the package reads them there, and a
service that finds neither does not start. The instructions list every English page in one line, grouped by folder
(`DOCS_INDEX`, in the cached prefix after the skills, about 2,900 tokens), so the model goes from the question to
`docs_read` in one step: a tool that returned the list would add a model call to every such question. `docs_read`
serves only what was read (a page id is looked up, never opened as a path), in the interface language when the page has
a German version, since its labels are the ones the user sees, and in English otherwise. Each page read is sent
again with every later call of the answer, so a page longer than `MAX_PAGE_CHARS` comes in parts: a part ends where a
section starts, names the headings it leaves out (`left_out`), and `section` reads the page from one of them on, so
no part of a page is out of reach. A section that is not on the page gets the page's headings back. An answer reads
at most `MAX_PAGES_PER_ANSWER` pages and `MAX_PARTS_PER_ANSWER` reads in all; another part of a page it has read is no
new page, so two long pages can each be read in two parts. An earlier answer's page goes to the model as its id and
title only. There is no search service
(embeddings, a vector store): some 80 pages with a one-line description each fit the instructions, and a list plus
page loading needs no moving part. The tool is not on `/mcp`, whose clients can read the docs site and its
`llms.txt` directly. Pages in a category the docs sidebar hides (`"className": "hidden"`) are left out,
as the site's `llms.txt` leaves them out; every other page needs a `description` in its front matter, which the list
shows and `tests/test_user_docs.py` checks. The assistant's tests run on every docs change (`.github/workflows/checks.yml`).

Prompt caching: every model call of an answer resends the instructions, tool definitions and the conversation so
far. OpenAI, Azure OpenAI, DeepSeek and Mistral cache that prefix by themselves; Claude (direct, Bedrock, Vertex) and
models behind OpenRouter that need it get explicit cache markers (`llm/providers.py`). The page note (language,
page, filters) travels in each user message (`prompt.with_note`), not in the instructions: it changes when the user
moves or filters, and anything that changed ahead of the conversation would make every call read it again. For the
same reason every call of an answer offers the same tools, except that the call after loading a skill that brings
tools adds them after the others (Skills, above), and the note on the answer's stage near the run's limits comes after
the conversation (`agent.StageNote`, below). Cached tokens are recorded per run and shown in the answer
details.

Reasoning: a reasoning model writes far more reasoning than tool calls and text (DeepSeek on the dev stack: about
nine tenths of its output), and that is most of an answer's time. `ASSISTANT_DEFAULT_REASONING_EFFORT` sets GOAT AI's
effort on an OpenAI, OpenAI-compatible, Azure or OpenRouter endpoint (`llm/providers.py`); unset leaves the model's
default. On the dev stack "low" cut the reasoning by about a third with the same results.

OpenRouter sends one model to many providers, which differ in price, speed and precision (some serve 4-bit weights),
and picks one per call unless told otherwise. An OpenRouter connection can therefore name its providers in order
(`provider_order`, with `allow_fallbacks` for when those fail); the connection test runs with them, so it tests the
pinned provider. Only OpenRouter connections take them (`llm/providers.normalize_connection`).

Long conversations: because every call resends the conversation, earlier answers' search results and reasoning soon made
up most of each call, and an answer ran into `ASSISTANT_RUN_MAX_TOKENS` after a few searches. So before each call
earlier answers' long tool results go to the model as their counts and their reasoning is left out
(`assistant/history.py`); what the answers said and the cards they showed stay, and the stored history keeps everything.
What an answer read about a dataset, its catalog record or a layer's fields (`history.KEPT_READS`), stays whole up to
`KEPT_READ_CHARS`: shortened to counts, the next answer read the same records again, most of all after an answer
that ended on a card with little text. The cap is there because a kept result is resent in every later call; a
bundle's record, which lists its datasets, grows with them and is shortened as before, and of the same call made in
several earlier answers only the newest result stays whole. The current answer's reads change none of the earlier
ones, so its calls keep their cached prefix.
And before either run limit, the model's next call is told to answer with what it found (`assistant/budget.py`), so a
long search ends in an answer, or in a card when the user has to choose, not only in the limit error. Every call of an
answer offers the same tools with the same instructions; the stage of the step (`answer_step` in
`assistant/tools/toolset.py`) applies as its calls run: a call the stage does not allow is refused with one line on
what to do instead (`STAGE_REFUSALS`), and counts toward the tool-call limit. The cards that show what the answer
found (`toolset.DISPLAY_TOOLS`) run in every stage, also past the tool-call limit, since an answer ends with them;
past the look-ups in one step only, since each such call is followed by a model call of the whole context, and one
that fails there counts as a call that did not run. A model that keeps calling what is refused or fails spends such a
call on each attempt, and no call may change the tools or the tool choice to stop it: a call sent with tool_choice
"none" read almost none of its prefix from the provider's cache, as if the tool definitions had been dropped on the
way. So the run ends instead (`agent.StageNote.after_node_run`): after a step none of whose calls ran, with the text
that step wrote, which the user has already seen; after a first such step without text, or with a card call that
failed (one more step for the corrected call), the run answers (`RunDeps.insisted`), and a second ends it with the
text written so far, or, when there is none, with a short closing text in the interface language
(`agent.CLOSING_TEXT`) in place of the model call. The step that answers with room for a card still runs three kinds
of calls besides the card, since a card that asks whether to do them takes the user a turn for a choice already
made: the change the user asked for (`style_update`, `map_update`, `workflow_update` where the page offers them,
`toolset.ANSWER_WRITES`), while that step and the answer step after it fit and the look-ups did not end for good
(a result refused for its size, responses without text), so reads that took an answer's look-ups never leave it
without the change it was for; `workflow_run` of a workflow the answer created and has not run, while
a read step and the answer step still fit and no other result waits to be written about, so its result is read
before the answer; and
`project_add_catalog_layer` of a dataset the user picked in the card that came with the message, as the add tool's
own check reads that pick (an id in a picked option's value or `adds`, or a member of a bundle one names;
`asks.answered_pick`). Nothing else: a workflow from an earlier answer, a second run in the step, a workflow whose
run the answer already started, whatever came of it (`RunDeps.run_attempts`), or a dataset picked in an earlier card
is refused (`ANSWER_STEP_REFUSALS`). The note offers them only when they apply, and the room for the run is decided
with the stage (`RunDeps.run_room`), so the note and the call agree; the room for a change is the same.
The note on the stage is the last content of the call, after the conversation, and goes only into what the model is
sent, not into the history (`agent.StageNote`); the stored request records its stage in its metadata instead
(`agent.STAGE_KEY`). An answer step that changed the tools and the instructions made the provider read almost none of
the answer from its cache, and so had to be sized as a call that misses it. Once an answer's look-ups end, they stay
ended. A finished workflow run's result the answer has not written about yet is the exception: the answer may
still read it with the project's read tools and `workflow_describe_tool` (what the result's fields and scales mean),
one call per layer the run saved and one more, at least `RESULT_READS` and at most `MAX_RESULT_READS` in all
(`budget.read_allowance`), also past the tool-call limit, while two calls fit before each read step: the read step and
the answer step. A read step prepared while that run's saved layers still wait for their look (`ToolEnv.compose_left`,
the room `budget.COMPOSE_CALLS` keeps) may also make the style and map writes (`toolset.compose_writes`, decided with
the stage in `RunDeps.compose_room`), and its note says so: a long answer otherwise read its result and ended with every
saved layer in its default style. A look-up keeps the same room after it, so a workflow run in an answer's last look-up still leaves
room to read its result; with room for the answer step alone it did not. Room for a third call, to ask a response
without text again, would keep the read step out of reach, so after a read near the
token limit, asking a response without text again can end the run at the limit (`run_limit`), before the fixed text
that `runs/turn.py` gives an answer without text once its retries are used up; a model that writes its text always
gets its answer in. The note that allows the card always asks for the text first, in the same response: cards that
came alone left the user a question with nothing said before it, and while a result is not yet in the text such a
card is refused. Reads of the result that reach the
tool-call limit in a step that may still look things up run past it too, from the same allowance: models read a
result's layers in one batch, and the limit cut such a batch halfway. The answer step keeps its room (`StepGuard`);
after reading, the run looks nothing else up. Allowed only the card, answers could not read more of their results,
and their attempts to read came out as cards; with three reads, a run that saved four layers left one unread. The
note names no budget, and says a card ends the answer: models repeated the word to users, and a note that promised
the next answer a fresh budget made them ask with a card for permission to go on. The instructions name it as a third
kind of GOAT note, after the language and page notes, to follow and never to quote, and tell answers to leave out how
the assistant works (budgets, limits, stages, its look-up steps).
`ASSISTANT_RUN_MAX_TOKENS` is sized for the map page: every call there carries the definitions of about 40 tools and,
once loaded, the `style-a-map` skill, so a call is several times larger than on the pages the budget was first sized for. Read
from the cache, an answer stays far below it; at half the size, an answer whose calls missed the cache, or that ran on
a provider without one, ended its look-ups after about three calls. With `ASSISTANT_RUN_MAX_TOOL_CALLS` it still
bounds a runaway answer.
`ASSISTANT_RUN_MAX_TOKENS` counts tokens read from the provider's cache at a tenth, roughly what they cost: every call
rereads the cached prefix, and counting it fully stopped answers on cheap rereads. The budget and the
hard limit count the same way, and the hard limit leaves room beyond the budget for one call that misses the
provider's cache (`budget.RunLimits`): the calls that end an answer are planned at the newest call's cache reads, or
the call's before it when that read more (`budget.NextCall.cached`), a miss charges those tokens in full, and such an overshoot costs tokens while a run failed at the limit costs the answer.
A provider that read nothing from its cache in the run gets room for one call of the newest call's context instead:
a call more than planned (a card refused until the result is written about, a call its stage refused) costs that
much.
The calls that end an answer are sized at their whole context, read from the run's messages (the newest call's input and
output plus the tool results the next call sends), with what the newest call read from the cache counted as cached
(`budget.call_cost`), or what the call before it read when the newest read less: a provider can serve one call
without its cache and writes the cache as it does, and planning every later call as a miss after one ended the
look-ups of a long conversation before the change it asked for. Two misses in a row are planned as misses, and a
provider that reports no cache reads pays the whole context for each. One more look-up is
allowed only while, after it, the read step and the answer step still fit with the run's largest step added; the card
while the answer step fits, since a card ends the answer, and otherwise the step answers in text. Within a step, calls
past the run's tool-call limit are refused as they run, and
every call let run counts toward that limit, failed ones too. A call a service failed twice for (a 429 or 5xx answer, no
answer in time, or none: `http.service_failed`) is refused on its next repeat without asking the service again
(`SERVICE_FAILED_TWICE` in `assistant/tools/toolset.py`); the first retry still runs, since a service can fail for a
moment. A 4xx answer does not count: it is the service's verdict on the call. A result that would leave the answer step
too little room is refused (`StepGuard`), which ends the run's look-ups (`answer_step` in `assistant/tools/toolset.py`).
The step's other calls go on, and where the answer step still fits after the run's first call (which is not checked),
the run answers with what it found instead of failing at a limit.

An answer also has to end in text. Pydantic AI asks again after a response without text or a tool call (only
reasoning, or nothing), with the same tools, and a model that gave one often gave the next alike until the run failed
on its output retries ("Exceeded maximum output retries"). It also takes any text that is not empty as the answer, so
an answer could end after its cards with a single space. Such an answer is asked for its text
(`agent.ends_with_text`); only the last retry's answer is taken as it is, since failing the run then would lose what
the user has already seen. The same check asks once per run for an answer in the other language than the user's
message, English or German (`agent.wrong_language`): the instructions and the note after a longer message say it
already, and still some answers came in the language of the data or of the interface. More wording did not help.
It reads both languages from grammar words and the verbs a request starts with (`assistant/language.py`, shared with
the evals' language check), only prose (no code, bold names, quotes, table rows or titles in a list), and acts only
when both are clear. An answer's language is clear with five grammar words of one language and at most a fifth as many
of the other, or with three and none of the other (`PURE_ANSWER_WORDS`): German answers of a sentence around a table
went out to English questions. A message of three words or more with no grammar word of either language (nouns, names, numbers)
shows none: the note names the interface language for it, as for a shorter one, and the check holds the answer to
that language, unless a German answer follows nouns with German letters. A message under three words, a card's answer,
a message that names a language or asks to translate, one with a few grammar words but no clear language, and an
answer of names or titles are never asked again, nor is an answer when another answer step does not fit in the run's
tokens. The answer already streamed is replaced, not added to: the check names its text parts
(`events.TextReplaced`, a `data-replaced-text` part naming them by the id each text-start carries in its provider
metadata), the dock leaves them out, live and after a reload (the stored parts keep them, marked), and the next
answer's history holds only the answer that replaced them (`runs/turn.py`, `without_replaced`). The retry counts with
the others, and its answer goes out whatever its language. And the second response of a run without a tool call or text beyond whitespace ends its
look-ups (`SILENT_RESPONSES` in `assistant/tools/toolset.py`): the next call is the answer step, told why
(`prompt.ANSWER_IN_TEXT`). A model can still give no text until Pydantic AI gives up. After a `workflow_run` that
succeeded and saved layers, with nothing written since, that would end the answer as a failure while the run card and
the layers are there: such an answer ends with a fixed text instead (`runs/turn.py`, `NO_ANSWER_CAVEAT`), a caveat the
dock shows in the user's language by its kind, the run completes, and a warning is logged. The next answer finds the
text in the history after everything the run found, so the user can ask for the numbers. Otherwise the answer still
fails: after a failed run or one without layers there are no numbers, and `workflow_last_run` shows no run card.

**One data policy.** The data tools send the model what the user can see, as far as a result fits the size cap
(`MAX_RESULT_BYTES` in `tools/runtime.py`): the same for every organization, in a run and over MCP. There was a second
mode, Restricted, which an admin could choose: it kept back rows, features, geometries, sums and means, sent nothing
that fewer than five features made up, and refused filters that compared values. It was removed. Two modes confused
admins and users; no organization in production used it; and it kept back what most analyses ask for, so the
assistant could build and run an analysis but not name its result, the residents reached. It also cost every data
tool a second, reduced form of its result and extra calls to processes to judge group sizes, and every new data tool
had to get one. An organization that does not want its data to reach GOAT AI's model switches GOAT AI off or connects
a model of its own choice (an own connection, without the fallback to GOAT AI). The dock's notice and the privacy policy say that the data the assistant reads
goes to the model. The column `organization_settings.data_policy` is no longer read: core keeps it until a later
migration drops it, so assistant pods of the earlier release keep working during a rolling deploy, and every save
writes `standard` to it (not the column's default, `restricted`), so such a pod, during the rollout or after a
rollback, reads every organization saved by this release as Standard. `PUT /settings` ignores the `data_policy` field
a web bundle of that release still sends. An organization that had chosen Restricted behaves like every other one;
its AI stays on.

**AI credits.** Answers of GOAT AI draw on the organization's pool of AI credits, which core owns with the
allowance, the trial amount and the price tiers (`apps/core/README.md`); the assistant holds none of these numbers and
calls core's two functions (`assistant/credits.py`). Before an answer, the run route (before the login) and
`RunManager.start_run` (when it resolves the model itself) ask `ai_credits_left`: with GOAT AI as the model and none
left, the answer is refused with 402 `ai_credits_used_up` and the date the pool is refilled, a trial's end for a trial,
and nothing is stored. An own connection is never checked; it only loses its GOAT AI fallback while the pool is empty.
NULL means no limit, which is also how billing off (self-hosted) looks, so the assistant needs no billing setting of
its own. A check that fails or takes longer than `CHECK_TIMEOUT_SECONDS` lets the answer run, as processes' credit
gate does, since charging comes after the answer; it is logged once until a check works again. When the answer ends,
outside the cancel scope and before its usage report, `charge_ai_answer` books it by its steps (its tool calls,
refused and failed ones included) under its run id, so an answer is booked once however often its end is recorded.
Which endings count is one function (`credits.charged`): an answer that succeeded; one that ran into the run's
limits (`run_limit`), since the question asked for more than an answer may take and these answers cost the most; one
that ran out of time (`run_timeout`) or that the user stopped, once it made its first step. Free are failures on our
side (the provider, an internal error), interrupted answers (a shutdown, or a lost lease, which the sweeper ends as
interrupted), and timeouts and stops before a step: an answer out of time without a step is a provider that hung.
The run's state is read once before the charge, so an answer ended elsewhere meanwhile (swept, stored as
interrupted) is not charged even when its owner finished it. Organizations without a limit are booked as well:
nothing refuses them, and the Usage page still shows their answers. A failed charge leaves the answer uncharged and,
like a failed check, is logged once until a charge works again, so a lasting cause writes no line per answer. The usage report (`UsageReported`, kept in the
answer's metadata) carries `goat_ai`, the AI credits and steps charged, and `hosted_in`
(`ASSISTANT_DEFAULT_HOSTED_IN`, also saved in `assistant.usage`), so the answer's details show what it cost and where
its model runs, and a later change of the setting never rewrites older answers. `/status` says with `goat_ai` whether
GOAT AI is the organization's model, so the dock shows the pool only where its answers draw on it (an own connection
with GOAT AI as its fallback does not). Both functions are SECURITY DEFINER
and not executable by everyone: an assistant role of its own gets EXECUTE on them from `sql/grants.sql`, by name.
Core's `initial_data` replaces its customer functions in place on every deploy, which keeps their grants; the
file's default privileges on the customer schema cover functions core adds later or re-creates after a drop, since a
dropped function loses its grants. A role set up with an earlier version of the file runs it again once;
`python -m assistant.dbcheck` reports a missing grant when the assistant starts.

Behind a connection pooler in transaction mode, set `POSTGRES_TRANSACTION_POOLER`: the pool then prepares no
statements on the server. The assistant holds no session state in Postgres (its locks are per transaction, its
streams go through Redis), so nothing else changes.

GOAT's authz functions read `customer.connection` since saved connections (connections are a resource type of
their own), so `sql/grants.sql` grants SELECT on it and `dbcheck` checks it: an assistant role of its own that was
set up before runs the file again, or `customer.can` fails partway through a session.

The credentials organizations store for their own model connections are encrypted with goatlib's `SecretBox`
(`goatlib.secrets`, shared with core's saved map connections, which use a key of their own), keyed from
`ASSISTANT_SECRETS_KEY` in `llm/vault.py`; `python -m assistant.llm.vault rotate` re-encrypts them after a new key
is put in front of the old one.

Tests need the local Postgres and Redis from the repo's `compose.yaml`: `uv run pytest apps/assistant/tests`.

Evals (by hand, never in CI; the regression workflows they keep do run in CI): see [evals/README.md](evals/README.md).
