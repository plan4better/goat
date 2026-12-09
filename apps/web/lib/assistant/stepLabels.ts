import type { DynamicToolUIPart } from "ai";

import type { Translate, TranslateOptions } from "@/lib/assistant/chips";
import { WRITE_TOOLS } from "@/lib/assistant/items";
import { UNDO_CHANGES_TOOL, typedUndo, wroteBack } from "@/lib/assistant/undoReply";

/** An argument longer than this is cut with an ellipsis, so a label stays on one line. */
export const ARGUMENT_CHARS = 40;

type Fields = Record<string, unknown>;

const fields = (value: unknown): Fields =>
  value && typeof value === "object" && !Array.isArray(value) ? (value as Fields) : {};

/** A non-empty string with its whitespace (line breaks included) collapsed to single spaces. */
const text = (value: unknown): string | undefined => {
  if (typeof value !== "string") return undefined;
  const collapsed = value.replace(/\s+/g, " ").trim();
  return collapsed || undefined;
};

/** `value` cut to `max` characters, the last of them an ellipsis when something was left out. */
export function clip(value: string, max: number = ARGUMENT_CHARS): string {
  const chars = Array.from(value);
  return chars.length > max
    ? `${chars
        .slice(0, max - 1)
        .join("")
        .trimEnd()}…`
    : value;
}

const outputOf = (step: DynamicToolUIPart): Fields => fields((step as { output?: unknown }).output);

/** The `catalog_search` arguments that narrow the result (the others rank, sort or page). */
const SEARCH_FILTERS = [
  "bbox",
  "themes",
  "language",
  "year",
  "license",
  "publisher",
  "type",
  "geographical_code",
  "geometry_type",
  "datetime",
  "nuts",
];

/** Set: not empty, and an array (the regions) with at least one entry. */
const isSet = (value: unknown): boolean =>
  Array.isArray(value) ? value.length > 0 : value !== undefined && value !== null && value !== "";

/** The `core_find` kinds that get a label of their own. */
const CORE_FIND_KINDS = ["project", "dataset", "workflow", "layout"];
/** The groups of a `core_find` result, all of them counted as found. */
const CORE_FIND_GROUPS = ["projects", "datasets", "workflows", "layouts", "templates"];

const filterCount = (input: Fields): number => SEARCH_FILTERS.filter((name) => isSet(input[name])).length;

const layerKey = (project: unknown, layerProjectId: number): string =>
  `${typeof project === "string" ? project : ""}:${layerProjectId}`;

const workflowKey = (id: unknown): string | undefined => {
  const value = text(id);
  return value ? `workflow:${value.toLowerCase()}` : undefined;
};

/**
 * The names an answer's steps returned: layers from `project_get_layers`, by
 * project and layer ID (a call without `project_id` stands for the open
 * project), and workflows from the steps that read, list or create them, by
 * ID. A call whose own result names nothing (a layer call that has not
 * returned yet or failed, a workflow change) names its layer or workflow from
 * here.
 */
export type StepNames = ReadonlyMap<string, string>;

export function stepNames(steps: DynamicToolUIPart[]): StepNames {
  const names = new Map<string, string>();
  const nameWorkflow = (id: unknown, name: unknown) => {
    const key = workflowKey(id);
    const label = text(name);
    if (key && label) names.set(key, label);
  };
  for (const step of steps) {
    if (step.state !== "output-available") continue;
    const output = outputOf(step);
    switch (step.toolName) {
      case "project_get_layers": {
        const projects = [fields(step.input).project_id, output.project_id];
        for (const layer of Array.isArray(output.layers) ? output.layers : []) {
          const { layer_project_id: id, name } = fields(layer);
          const label = text(name);
          if (typeof id !== "number" || !label) continue;
          projects.forEach((project) => names.set(layerKey(project, id), label));
        }
        break;
      }
      case "workflow_get":
        nameWorkflow(output.workflow_id, output.name);
        break;
      case "workflow_create":
      case "workflow_create_from_template": {
        const workflow = fields(output.workflow);
        nameWorkflow(workflow.id, workflow.name);
        break;
      }
      case "project_get_workflows":
        for (const workflow of Array.isArray(output.workflows) ? output.workflows : []) {
          const { id, name } = fields(workflow);
          nameWorkflow(id, name);
        }
        break;
      default:
        break;
    }
  }
  return names;
}

/** The layer a tool call reads, quoted by name, or "layer 87152" when no name is known. */
function layerOf(step: DynamicToolUIPart, names: StepNames, t: Translate): string | undefined {
  const input = fields(step.input);
  const id = typeof input.layer_project_id === "number" ? input.layer_project_id : undefined;
  const name =
    text(outputOf(step).layer) ?? (id === undefined ? undefined : names.get(layerKey(input.project_id, id)));
  if (name) return t("assistant_step_quoted", { value: clip(name) });
  return id === undefined ? undefined : t("assistant_step_layer_id", { id });
}

/** A label's text key and the values it interpolates. */
interface LabelKey {
  key: string;
  values?: TranslateOptions;
}

function labelKey(step: DynamicToolUIPart, names: StepNames, t: Translate): LabelKey {
  const input = fields(step.input);
  const output = outputOf(step);
  const quoted = (value: string) => t("assistant_step_quoted", { value: clip(value) });
  switch (step.toolName) {
    case "core_find": {
      const query = text(input.query);
      if (!query) break;
      // One kind names it; "any" (or none given) is the general search.
      const kind = text(input.kind);
      const key =
        kind && CORE_FIND_KINDS.includes(kind)
          ? `assistant_tool_core_find_${kind}_query`
          : "assistant_tool_core_find_query";
      return { key, values: { query: quoted(query) } };
    }
    case "core_find_layers": {
      const query = text(input.query);
      if (query) return { key: "assistant_tool_core_find_layers_query", values: { query: quoted(query) } };
      break;
    }
    case "catalog_search": {
      const query = text(input.q);
      const count = filterCount(input);
      if (query && count) {
        return {
          key: "assistant_tool_catalog_search_query_filters",
          values: { query: quoted(query), count },
        };
      }
      if (query) return { key: "assistant_tool_catalog_search_query", values: { query: quoted(query) } };
      if (count) return { key: "assistant_tool_catalog_search_filters", values: { count } };
      break;
    }
    case "catalog_get_record": {
      const title = text(output.title) ?? text(fields(output.properties).title) ?? text(input.item_id);
      if (title) return { key: "assistant_tool_catalog_get_record_title", values: { title: quoted(title) } };
      break;
    }
    case "catalog_find_region": {
      const name = text(input.name);
      if (name) return { key: "assistant_tool_catalog_find_region_name", values: { name: quoted(name) } };
      break;
    }
    case "catalog_suggest_terms": {
      const prefix = text(input.prefix);
      if (prefix) {
        return { key: "assistant_tool_catalog_suggest_terms_prefix", values: { prefix: quoted(prefix) } };
      }
      break;
    }
    case "project_get_layers": {
      const project = text(output.name);
      if (project) {
        return { key: "assistant_tool_project_get_layers_project", values: { project: quoted(project) } };
      }
      break;
    }
    // Named by project: an answer often reads the workflows of several.
    case "project_get_workflows":
    case "project_get_layouts": {
      const project = text(output.project_name);
      if (project) {
        return { key: `assistant_tool_${step.toolName}_project`, values: { project: quoted(project) } };
      }
      break;
    }
    case "project_get_fields": {
      const layer = layerOf(step, names, t);
      if (layer) return { key: "assistant_tool_project_get_fields_layer", values: { layer } };
      break;
    }
    case "project_sample_features": {
      const layer = layerOf(step, names, t);
      if (layer) return { key: "assistant_tool_project_sample_features_layer", values: { layer } };
      break;
    }
    case "project_area_statistics": {
      const layer = layerOf(step, names, t);
      if (layer) return { key: "assistant_tool_project_area_statistics_layer", values: { layer } };
      break;
    }
    case "project_count_features": {
      const layer = layerOf(step, names, t);
      if (layer) {
        const filtered = input.filter !== undefined && input.filter !== null;
        return {
          key: filtered
            ? "assistant_tool_project_count_features_layer_filtered"
            : "assistant_tool_project_count_features_layer",
          values: { layer },
        };
      }
      break;
    }
    case "project_field_statistics": {
      const layer = layerOf(step, names, t);
      const field = text(input.field) ?? text(output.field);
      if (layer && field) {
        return {
          key: "assistant_tool_project_field_statistics_field",
          values: { field: quoted(field), layer },
        };
      }
      break;
    }
    case "workflow_get": {
      const name = text(output.name);
      if (name) return { key: "assistant_tool_workflow_get_name", values: { name: quoted(name) } };
      break;
    }
    // The workflow the step made, by name; its card follows the step list.
    case "workflow_create":
    case "workflow_create_from_template": {
      const name = text(fields(output.workflow).name);
      if (name) return { key: "assistant_tool_workflow_create_name", values: { name: quoted(name) } };
      break;
    }
    // The changed workflow, named by the steps that read or made it: its result names none.
    // This text and the added dataset's quote the name themselves, so it goes in unquoted.
    case "workflow_update": {
      const key = workflowKey(input.workflow_id);
      const name = key && names.get(key);
      if (name) return { key: "assistant_tool_workflow_update_name", values: { name: clip(name) } };
      break;
    }
    // The dataset the add put into the project, by its layer's name; a bundle's several layers keep the plain label.
    case "project_add_catalog_layer": {
      const layers = Array.isArray(output.layers) ? output.layers : [];
      const name = layers.length === 1 ? text(fields(layers[0]).name) : undefined;
      if (name) return { key: "assistant_tool_project_add_catalog_layer_name", values: { name: clip(name) } };
      break;
    }
    // A new style, by the name its result gives; a style changed in place keeps the plain label.
    case "style_update": {
      const name = output.created === true ? text(output.name) : undefined;
      if (name) return { key: "assistant_tool_style_update_created", values: { name: clip(name) } };
      break;
    }
    // Nothing stored: a removal that waits for the user's pick (the layers to ask about), else a view for the page.
    // The tool lists a view among what it applied.
    case "map_update": {
      const { applied, confirm, view } = output;
      if (!Array.isArray(applied) || applied.some((op) => fields(op).op !== "set_view")) break;
      if (Array.isArray(confirm) && confirm.length) {
        return {
          key:
            confirm.length > 1
              ? "assistant_tool_map_update_confirm_several"
              : "assistant_tool_map_update_confirm",
        };
      }
      if (Object.keys(fields(view)).length) return { key: "assistant_tool_map_update_view" };
      break;
    }
    // What came of a typed undo: nothing to take back, or a check of what was changed since (with a part taken
    // back already). An undo that went through, and one that did not, keep the plain label.
    case UNDO_CHANGES_TOOL: {
      const undo = typedUndo(step);
      if (undo?.status === "nothing") return { key: "assistant_tool_undo_changes_nothing" };
      if (undo?.status === "changed") {
        return {
          key: wroteBack(undo.restored)
            ? "assistant_tool_undo_changes_partly"
            : "assistant_tool_undo_changes_changed",
        };
      }
      break;
    }
    // The new layer by the name the call gives it, while it runs and after.
    case "project_create_layer": {
      const name = text(input.name);
      if (name) return { key: "assistant_tool_project_create_layer_name", values: { name: clip(name) } };
      break;
    }
    // A load first answers what it would load and asks (status "ask"), then loads after the pick, or hands a long
    // job to the background ("running").
    case "project_fetch_features":
    case "project_fetch_pt_network": {
      const name = text(output.name) ?? text(input.name);
      if (!name) break;
      // A label's `_running` form is the step still running: a job left running is `_background`.
      const status = output.status === "ask" ? "_ask" : output.status === "running" ? "_background" : "";
      return { key: `assistant_tool_${step.toolName}_name${status}`, values: { name: clip(name) } };
    }
    default:
      break;
  }
  return { key: `assistant_tool_${step.toolName}` };
}

/**
 * The line a step shows: what the tool does, with its main argument when the
 * call carries one (the search words, the layer, the field). A call without
 * that argument, and a tool without a main argument, shows the plain label.
 * A step still running says what it is doing (`running`): each label has a
 * present-tense form under `<key>_running`, and a tool without one says
 * "Working…". The values are user and model text: the caller passes a
 * translator that does not escape them (`plainTranslate`), because React
 * renders them as text.
 */
export function stepLabel(step: DynamicToolUIPart, names: StepNames, t: Translate, running = false): string {
  const { key, values } = labelKey(step, names, t);
  if (running) return t(`${key}_running`, { ...values, defaultValue: t("assistant_step_working") });
  return t(key, { ...values, defaultValue: step.toolName });
}

const list = (value: unknown): unknown[] => (Array.isArray(value) ? value : []);
const num = (value: unknown): number | undefined => (typeof value === "number" ? value : undefined);

/** The number of items a card tool's result shows. */
const shownCount = (output: Fields): number =>
  list(output.groups).reduce<number>((sum, group) => {
    const rows = fields(group);
    return sum + list(rows.items ?? rows.records).length;
  }, 0);

/**
 * What a finished step found, in a few words after its label ("47 datasets",
 * "12 layers · 7 projects"). None for a step whose result shows elsewhere (a
 * suggestion card) or says nothing countable. Counts only: never field values.
 */
export function stepResult(step: DynamicToolUIPart, t: Translate): string | undefined {
  if (step.state !== "output-available") return undefined;
  const output = outputOf(step);
  // An answer stored while a data policy could keep results back may hold one: nothing to count.
  if (output.withheld === true) return undefined;
  const count = (key: string, value: number | undefined) =>
    value === undefined ? undefined : value === 0 ? t("assistant_result_none") : t(key, { count: value });
  switch (step.toolName) {
    case "catalog_search":
      return count("assistant_result_datasets", num(output.numberMatched));
    case "catalog_describe":
      return count("assistant_result_datasets", num(output.items));
    case "catalog_find_region": {
      const regions = list(output.regions).map(fields);
      if (regions.length === 1) {
        return [text(regions[0].nuts_id), text(regions[0].name)].filter(Boolean).join(" ") || undefined;
      }
      return count("assistant_result_regions", regions.length);
    }
    case "catalog_suggest_terms":
      return count("assistant_result_terms", list(output.matches).length);
    case "core_find":
      return count(
        "assistant_result_found",
        CORE_FIND_GROUPS.reduce((sum, group) => sum + list(output[group]).length, 0)
      );
    case "core_find_layers": {
      const layers = list(output.layers).map(fields);
      const total = num(output.total) ?? layers.length;
      if (!total) return t("assistant_result_none");
      const projects = new Set(layers.map((layer) => layer.project_id)).size;
      return [
        t("assistant_result_layers", { count: total }),
        // Only the listed layers name their project; a cut list would undercount.
        total === layers.length && projects ? t("assistant_result_projects", { count: projects }) : undefined,
      ]
        .filter(Boolean)
        .join(" · ");
    }
    case "project_get_layers":
      return count("assistant_result_layers", list(output.layers).length);
    case "project_get_fields":
      return count("assistant_result_fields", list(output.fields).length);
    case "project_get_workflows":
      return count("assistant_result_workflows", list(output.workflows).length);
    case "project_get_layouts":
      return count("assistant_result_layouts", list(output.layouts).length);
    case "project_count_features":
      return count("assistant_result_features", num(output.count));
    case "project_fetch_features":
      return output.status === "loaded"
        ? count("assistant_result_features", num(output.features))
        : undefined;
    case "project_area_statistics":
      return count("assistant_result_features", num(output.feature_count));
    case "project_field_statistics":
      return output.kind === "categorical"
        ? count("assistant_result_values", num(output.distinct_count) ?? list(output.values).length)
        : count("assistant_result_features", num(output.feature_count));
    case "project_sample_features":
      return count("assistant_result_features", list(output.features).length);
    case "catalog_show_records":
    case "core_show_items":
      return count("assistant_result_shown", shownCount(output));
    default:
      return undefined;
  }
}

/** The states of a call that has not returned yet. */
const RUNNING_STATES: ReadonlySet<string> = new Set([
  "input-streaming",
  "input-available",
  "approval-requested",
  "approval-responded",
]);

/** A call that has not returned yet; under way only while its answer runs. */
export const stepRunning = (step: DynamicToolUIPart): boolean => RUNNING_STATES.has(step.state);

const WRITES: ReadonlySet<string> = new Set<string>(WRITE_TOOLS);

/** The results of a typed undo that did not go through: another undo under way, or refused. */
const UNDO_NOT_RUN: ReadonlySet<string> = new Set(["under_way", "failed"]);

/**
 * A step that did not go through: a call that failed, or a typed undo that
 * returned without running (another undo of the same answer under way, or
 * refused).
 */
export const stepFailed = (step: DynamicToolUIPart): boolean =>
  step.state === "output-error" || UNDO_NOT_RUN.has(typedUndo(step)?.status ?? "");

/**
 * The failed steps of an answer that it recovered from, by call ID, when the
 * answer does not end on a failure: a failed read with any later step that
 * succeeded, and a failed write with a later call of the same tool that
 * succeeded. A write its tool never got past (a run that failed, then only
 * reads), and every failure of an answer that ends on one, stays a failure.
 * Most are refusals the model corrected in its next call.
 */
export function recoveredSteps(answer: DynamicToolUIPart[]): Set<string> {
  const recovered = new Set<string>();
  if (!answer.length || stepFailed(answer[answer.length - 1])) return recovered;
  const succeeded = new Set<string>();
  for (let index = answer.length - 1; index >= 0; index -= 1) {
    const step = answer[index];
    if (stepFailed(step)) {
      if (WRITES.has(step.toolName) ? succeeded.has(step.toolName) : succeeded.size > 0) {
        recovered.add(step.toolCallId);
      }
    } else if (step.state === "output-available") {
      succeeded.add(step.toolName);
    }
  }
  return recovered;
}

/** One line of the step list: a call, with the rejected attempts it replaced. */
export interface StepRow {
  step: DynamicToolUIPart;
  /**
   * Failed calls the model corrected: of a read, right before `step`; of a write, the failed calls of its tool
   * since that tool's previous success, anywhere in the answer. A line that stands for `repeats` holds theirs too.
   */
  rejected: DynamicToolUIPart[];
  /** Finished writes after `step` among the rows shown, same label (`foldRepeatedWrites`): the line stands for them too. */
  repeats?: DynamicToolUIPart[];
}

/**
 * The failed write calls the answer corrected, by the call that succeeded:
 * each successful write takes the failed calls of its tool since that tool's
 * previous success. A failed write that no success of its tool follows is no
 * one's (it stays a failure), and a call still running or stopped is no success,
 * nor is a typed undo that returned without going through (`stepFailed`).
 */
function correctedWrites(answer: DynamicToolUIPart[]): Map<string, DynamicToolUIPart[]> {
  const corrected = new Map<string, DynamicToolUIPart[]>();
  const pending = new Map<string, DynamicToolUIPart[]>();
  for (const step of answer) {
    if (!WRITES.has(step.toolName)) continue;
    const attempts = pending.get(step.toolName) ?? [];
    if (stepFailed(step)) {
      pending.set(step.toolName, [...attempts, step]);
    } else if (step.state === "output-available") {
      if (attempts.length) corrected.set(step.toolCallId, attempts);
      pending.delete(step.toolName);
    }
  }
  return corrected;
}

/**
 * The step list's rows. A failed read that is immediately followed by a
 * successful call of the same tool is folded into that call (the model fixed
 * its input and retried), so the list shows one step. A failed write is folded
 * into the next successful call of the same tool anywhere in the answer
 * (`answer`, the group's own steps when absent): the row of that call holds
 * it, and the group that holds the attempt shows no row for it. Any other
 * failure stays a row of its own.
 */
export function stepRows(steps: DynamicToolUIPart[], answer: DynamicToolUIPart[] = steps): StepRow[] {
  const corrected = correctedWrites(answer);
  const taken = new Set([...corrected.values()].flat().map((step) => step.toolCallId));
  const rows: StepRow[] = [];
  let failed: DynamicToolUIPart[] = [];
  const flush = () => {
    failed.forEach((step) => rows.push({ step, rejected: [] }));
    failed = [];
  };
  for (const step of steps) {
    if (taken.has(step.toolCallId)) continue;
    if (failed.length && failed[0].toolName !== step.toolName) flush();
    const attempts = corrected.get(step.toolCallId);
    if (attempts) {
      rows.push({ step, rejected: attempts });
    } else if (stepFailed(step)) {
      failed.push(step);
    } else if (step.state === "output-available" && failed.length) {
      rows.push({ step, rejected: failed });
      failed = [];
    } else {
      flush();
      rows.push({ step, rejected: [] });
    }
  }
  flush();
  return rows;
}

/**
 * The kind each tool's steps count as in a group's summary ("searched the
 * catalog 4 times"); its text is `assistant_steps_<kind>`, with plural forms.
 * Tools that do the same for the user share a kind. A write tool has none: its
 * steps never fold (`staysVisible`). A tool missing here counts as a step.
 */
const STEP_KINDS: Record<string, string> = {
  catalog_search: "catalog_search",
  catalog_get_record: "catalog_record",
  catalog_find_region: "region",
  catalog_suggest_terms: "terms",
  catalog_describe: "catalog_filters",
  catalog_propose_filters: "proposed_filters",
  map_propose_view: "map_view",
  map_find_address: "address",
  catalog_show_records: "shown",
  core_show_items: "shown",
  core_find: "content_search",
  core_find_layers: "content_search",
  core_whoami: "account",
  core_page_context: "page_context",
  project_get_layers: "layers",
  project_get_fields: "fields",
  project_sample_features: "samples",
  project_count_features: "counts",
  project_field_statistics: "statistics",
  project_area_statistics: "statistics",
  project_group_statistics: "statistics",
  project_get_workflows: "workflows",
  project_get_layouts: "layouts",
  ask_user: "ask",
  skills_load: "instructions",
  docs_read: "docs",
  document_read: "documents",
  workflow_tools: "tools",
  workflow_describe_tool: "tools",
  workflow_find_templates: "templates",
  workflow_check_draft: "draft_check",
  workflow_last_run: "workflow_last_run",
  workflow_get: "workflow_read",
  style_get: "style_read",
  style_catalog: "style_catalog",
};

/** Every kind a summary may name, with the one for tools the dock does not know. */
export const STEP_KIND_NAMES: readonly string[] = [...new Set([...Object.values(STEP_KINDS), "other"])];

/** The most kinds a summary names; the steps of the others are counted together. */
const SUMMARY_KINDS = 3;

/**
 * The project a project tool reads, as a summary counts it: a call without
 * `project_id`, or with the open project's ID (in any case), reads the open
 * project ("").
 */
const projectOf = (step: DynamicToolUIPart, openProject: string | null): string => {
  const project = text(fields(step.input).project_id)?.toLowerCase();
  return !project || project === openProject?.toLowerCase() ? "" : project;
};

/** The layer a layer tool reads, by project and layer ID. */
const layerOfInput = (step: DynamicToolUIPart, openProject: string | null): string | undefined => {
  const id = fields(step.input).layer_project_id;
  return typeof id === "number" ? `${projectOf(step, openProject)}:${id}` : undefined;
};

/** The inputs that name a statistic's layer; the others shape what it computes. */
const LAYER_INPUTS: ReadonlySet<string> = new Set(["project_id", "layer_project_id"]);

/**
 * `value` as JSON that is the same for equal inputs: object keys in sorted
 * order, null values left out as absent ones are. Arrays keep their order.
 */
const canonical = (value: unknown): string =>
  JSON.stringify(value, (_key, inner: unknown) =>
    inner && typeof inner === "object" && !Array.isArray(inner)
      ? Object.fromEntries(
          Object.entries(inner as Fields)
            .filter(([, entry]) => entry !== null)
            .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))
        )
      : inner
  ) ?? "";

/**
 * What the kinds whose text names a number of things count ("read 6 catalog
 * records", "the fields of 2 layers"): the input that names the thing, so two
 * calls about the same thing count once. A statistic is named by its layer and
 * every other input (field, filter, breaks, method): the same layer with
 * another filter is another result. A call that names nothing counts on its
 * own. Every other kind counts calls, and its text says "N times".
 */
const COUNTED_BY: Record<
  string,
  (step: DynamicToolUIPart, openProject: string | null) => string | undefined
> = {
  catalog_record: (step) => text(fields(step.input).item_id),
  region: (step) => text(fields(step.input).name)?.toLocaleLowerCase(),
  layers: projectOf,
  workflows: projectOf,
  layouts: projectOf,
  fields: layerOfInput,
  statistics: (step, openProject) => {
    const layer = layerOfInput(step, openProject);
    if (layer === undefined) return undefined;
    const shape = Object.entries(fields(step.input)).filter(([name]) => !LAYER_INPUTS.has(name));
    return `${step.toolName}:${layer}:${canonical(Object.fromEntries(shape))}`;
  },
  instructions: (step) => text(fields(step.input).name),
  docs: (step) => text(fields(step.input).page),
  workflow_last_run: (step) => text(fields(step.input).workflow_id),
  workflow_read: (step) => text(fields(step.input).workflow_id),
  // A style by its layer and ID (none: the active one); reading another part of it is the same style.
  style_read: (step, openProject) => {
    const layer = layerOfInput(step, openProject);
    const style = text(outputOf(step).style_id) ?? text(fields(step.input).style_id) ?? "";
    return layer === undefined ? undefined : `${layer}:${style}`;
  },
};

/**
 * A line of its own next to a group's summary, never folded away: a write, a
 * failure, and once the answer no longer runs, a step the run left without a
 * result (stopped).
 */
export const staysVisible = (row: StepRow, running: boolean): boolean =>
  WRITES.has(row.step.toolName) || stepFailed(row.step) || (!running && stepRunning(row.step));

/**
 * A write that returned: one that a line of repeats may stand for, with the attempts it corrected. A typed
 * undo keeps a line per call: a second call takes nothing more back.
 */
const repeatable = (row: StepRow): boolean =>
  WRITES.has(row.step.toolName) &&
  row.step.toolName !== UNDO_CHANGES_TOOL &&
  row.step.state === "output-available";

/**
 * The step rows with the finished writes that say the same ("Changed the
 * style" five times) folded into the first one's row: its `repeats` hold the
 * other calls, its `rejected` the attempts each of them corrected, and the
 * line shows once, with the count. By default only rows right next to each
 * other in `rows` fold (a list in the answer's order): a failed or running
 * step, a read or another label in between ends the run. `anywhere`: every
 * finished write with the same label folds, wherever it sits in `rows` (the
 * lines a closed group shows). The caller passes the rows it shows.
 */
export function foldRepeatedWrites(
  rows: StepRow[],
  names: StepNames,
  t: Translate,
  anywhere = false
): StepRow[] {
  const folded: StepRow[] = [];
  // The row each label folds into: with `anywhere` every label's first, else only the last row's.
  const lines = new Map<string, number>();
  for (const row of rows) {
    const own = repeatable(row) ? stepLabel(row.step, names, t) : null;
    const at = own === null ? undefined : lines.get(own);
    if (own !== null && at !== undefined) {
      const line = folded[at];
      folded[at] = {
        ...line,
        rejected: [...line.rejected, ...row.rejected],
        repeats: [...(line.repeats ?? []), row.step],
      };
      continue;
    }
    if (!anywhere) lines.clear();
    if (own !== null) lines.set(own, folded.length);
    folded.push(row);
  }
  return folded;
}

/**
 * The summary line of a group of steps: the steps that fold away counted by
 * kind, in the order the kinds first appear ("Searched the catalog 4 times,
 * read 6 catalog records, looked up a region"), at most three kinds and then
 * "and N more steps". The kinds' texts start in lower case; the line starts
 * with a capital. `running`: the answer still runs. `openProject`: the
 * project the answer's tools read when a call names none.
 */
export function groupSummary(
  rows: StepRow[],
  t: Translate,
  running: boolean,
  openProject: string | null = null
): string {
  const counts = new Map<string, { things: Set<string>; steps: number }>();
  for (const row of rows) {
    if (staysVisible(row, running)) continue;
    const kind = STEP_KINDS[row.step.toolName] ?? "other";
    const entry = counts.get(kind) ?? { things: new Set<string>(), steps: 0 };
    entry.things.add(COUNTED_BY[kind]?.(row.step, openProject) ?? row.step.toolCallId);
    entry.steps += 1;
    counts.set(kind, entry);
  }
  const kinds = [...counts];
  const named = kinds
    .slice(0, SUMMARY_KINDS)
    .map(([kind, { things }]) => t(`assistant_steps_${kind}`, { count: things.size }));
  const rest = kinds.slice(SUMMARY_KINDS).reduce((sum, [, { steps }]) => sum + steps, 0);
  const more = rest ? ` ${t("assistant_steps_more", { count: rest })}` : "";
  const line = `${named.join(", ")}${more}`;
  return line.charAt(0).toUpperCase() + line.slice(1);
}
