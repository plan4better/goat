// A dataset step's filter for the filter panel. The workflow stores it as `{op, expressions}` (FilterExpression), not
// as CQL: goatlib's `workflow_runner.convert_filter_to_cql` reads it when the workflow runs and the assistant reads
// and writes it, so that is the shape it keeps. Older steps hold CQL (`{op, args}`) and keep CQL.
//
// A stored row the panel shows as a condition reads as one; an area or a row no condition says is a custom row
// holding the CQL it filters by (for the previews) and goes back as it was stored. A row the user did not change goes
// back as it was stored too, so opening and editing one row never rewrites the others.
import {
  type AreaCondition,
  type AreaPiece,
  type FilterArea,
  type PolygonCoords,
  areaGeometry,
  areaNotes,
  pointCount,
  readArea,
  readAreaNotes,
} from "@/lib/filter/area";
import { FILTER_OPERATORS } from "@/lib/filter/generated/operators";
import {
  type CustomRow,
  type Fields,
  type FilterCondition,
  type FilterModel,
  type FilterOp,
  type FilterRow,
  isCustomRow,
} from "@/lib/filter/model";
import { readFilter } from "@/lib/filter/read";
import { operatorsFor, rowToCql, takesValue } from "@/lib/filter/rows";
import { writeFilter } from "@/lib/filter/write";
import type { FieldType } from "@/lib/style/compile/types";
import { type JsonObject, isObject } from "@/lib/style/json";
import { type FilterExpression, FilterType } from "@/lib/validations/workflow";

/** A dataset step's filter in the shape the workflow stores. */
export type NodeFilter = { op: "and" | "or"; expressions: FilterExpression[] };

const FILTER_OPS = new Set<string>(Object.values(FILTER_OPERATORS).flat());
const RANGES = new Set<FilterOp>(["is_between", "is_not_between"]);
const LISTS = new Set<FilterOp>(["includes", "excludes"]);
const DAYS = new Set<FilterOp>(["in_the_last", "not_in_the_last"]);

const typeIn = (fields: Fields, field: string): FieldType | undefined =>
  Object.prototype.hasOwnProperty.call(fields, field) ? fields[field] : undefined;

const scalar = (value: unknown): value is string | number | boolean =>
  ["string", "number", "boolean"].includes(typeof value);

/** A picked date as the filter's rows take it. The picker gave a wall time read as UTC: on a date field the day, the
 * start of a day as the day, another moment in UTC. */
const filterDate = (value: string, fieldType?: FieldType): string => {
  if (fieldType === "date" || /T00:00(:00)?$/.test(value)) return value.slice(0, 10);
  return /T\d{2}:\d{2}(:\d{2})?$/.test(value) ? `${value}Z` : value;
};

/** A picked moment as the filter's rows hold it (`2024-01-01T10:30:00Z`, a day's start as the day); other values as
 * they are. The old panel stored the picker's wall time without its zone mark: it stays read as UTC, as the runner
 * reads it. The panel now stores the instant the browser's time names, with its zone (`lib/filter/moments.ts`). */
const rowValue = (value: unknown, type: FieldType | undefined): unknown =>
  typeof value === "string" && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?$/.test(value)
    ? filterDate(value, type)
    : value;

/** A range stored before as `low-high` text. */
const LEGACY_RANGE = /^\s*(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\s*$/;

/** A stored logical row as the panel's condition, or null when no condition says it the same. */
function expressionCondition(expression: Record<string, unknown>, fields: Fields): FilterCondition | null {
  const { attribute: field, expression: op, value } = expression;
  if (expression.type === FilterType.Spatial || typeof field !== "string" || !field || typeof op !== "string")
    return null;
  // The assistant writes "is true" as `is` with true.
  if (op === "is" && typeof value === "boolean") return { field, op: value ? "is_true" : "is_false" };
  if (!FILTER_OPS.has(op)) return null;
  const filterOp = op as FilterOp;
  const type = typeIn(fields, field);
  if (type && !operatorsFor(type).includes(filterOp)) return null;
  if (!takesValue(filterOp)) return { field, op: filterOp };
  if (RANGES.has(filterOp)) {
    if (Array.isArray(value) && value.length === 2 && value.every(scalar))
      return { field, op: filterOp, value: rowValue(value[0], type), value2: rowValue(value[1], type) };
    const legacy = typeof value === "string" ? LEGACY_RANGE.exec(value) : null;
    return legacy ? { field, op: filterOp, value: Number(legacy[1]), value2: Number(legacy[2]) } : null;
  }
  if (LISTS.has(filterOp))
    return Array.isArray(value) && value.length && value.every(scalar)
      ? { field, op: filterOp, value }
      : null;
  if (DAYS.has(filterOp)) {
    const days = Number(value);
    return Number.isInteger(days) && days > 0 ? { field, op: filterOp, value: days } : null;
  }
  return scalar(value) ? { field, op: filterOp, value: rowValue(value, type) } : null;
}

/** The CQL a stored row the panel shows as custom filters by, as the workflow runner writes it; null when there is
 * none. */
function expressionCql(expression: Record<string, unknown>): unknown {
  const property = { property: typeof expression.attribute === "string" ? expression.attribute : "geom" };
  if (expression.expression === "s_intersects") {
    const { value } = expression;
    try {
      const geometry: unknown = typeof value === "string" ? JSON.parse(value) : value;
      return isObject(geometry) ? { op: "s_intersects", args: [property, geometry] } : null;
    } catch {
      return null;
    }
  }
  if (expression.expression === "is_empty_string") return { op: "=", args: [property, ""] };
  if (expression.expression === "is_not_empty_string") return { op: "<>", args: [property, ""] };
  return null;
}

const expressionsOf = (filter: unknown): Record<string, unknown>[] | null =>
  isObject(filter) && Array.isArray(filter.expressions) ? filter.expressions.filter(isObject) : null;

/** A stored row's id: its own, or for a row stored without one its position. */
const expressionId = (expression: Record<string, unknown>, at: number) =>
  typeof expression.id === "string" && expression.id ? expression.id : `e${at}`;

/** A filter stored as CQL (older steps): `args` and no `expressions`. */
const storedAsCql = (filter: unknown): filter is JsonObject =>
  isObject(filter) && Array.isArray(filter.args) && !Array.isArray(filter.expressions);

// The step's area. One stored row says it: `{id: "area", type: "spatial", expression: "s_intersects", value, layers,
// notes}`. `value` is the GeoJSON text of the regions it holds (`notes` say which: area.ts), `layers` the layers whose
// features it also takes, each as a reference the run reads (`layer`, its entry in the project, and a `filter` of the
// rows the dataset step's own filter stores): never the features' geometry. A feature is kept when it touches any of
// them. Only the row with id "area" is the area: a spatial row under another id (the assistant's regions, copied layer
// filters) stays a custom row.

/** The region pieces' source in `AreaPiece` (the map's `REGION_SOURCE`). */
const REGION = "region";
const AREA_ID = "area";
const PICKED_ID = "area-picked";

/** What the editor knows of the layers an area refers to, by dataset id. */
export type AreaLayerMeta = ReadonlyMap<string, { projectLayerId?: number; name?: string }>;

/** The area row is the one with id "area", whether it holds regions, layers or both (goatlib's `is_area_row`). It holds
 * for every other row, also when they match any. A spatial row under another id is a plain row. */
const isAreaRow = (expression: Record<string, unknown>) => expression.id === AREA_ID;

/** A layer's stored condition as a piece: none is every feature, one `includes` of names the picked features, any
 * other what it says, kept as stored. */
function layerPiece(entry: Record<string, unknown>, fields: Fields): AreaPiece | null {
  if (typeof entry.layerId !== "string" || !entry.layerId) return null;
  const base = { kind: "features" as const, source: entry.layerId, features: [], polygons: [] };
  const expressions = expressionsOf(entry.filter);
  if (!expressions?.length) return { ...base, all: true };
  const [only] = expressions;
  if (
    expressions.length === 1 &&
    only.expression === "includes" &&
    typeof only.attribute === "string" &&
    Array.isArray(only.value) &&
    only.value.length > 0 &&
    only.value.every((v) => typeof v === "string")
  )
    return {
      ...base,
      column: only.attribute,
      features: (only.value as string[]).map((name) => ({ id: name, name, n: 0 })),
    };
  const condition: AreaCondition = {
    match: isObject(entry.filter) && entry.filter.op === "or" ? "any" : "all",
    rows: expressions.map((expression) => {
      const row = expressionCondition(expression, fields);
      return row ?? { field: String(expression.attribute ?? ""), op: String(expression.expression ?? "") };
    }),
    stored: entry.filter as Record<string, unknown>,
  };
  return { ...base, condition };
}

function readAreaRow(expression: Record<string, unknown>, fields: Fields): FilterArea | undefined {
  const pieces: AreaPiece[] = [];
  if (typeof expression.value === "string" && expression.value) {
    try {
      const geometry: unknown = JSON.parse(expression.value);
      const property = typeof expression.attribute === "string" ? expression.attribute : "geom";
      const read = readArea(
        { op: "s_intersects", args: [{ property }, geometry] },
        readAreaNotes(expression.notes),
        true
      );
      if (read) pieces.push(...read.pieces);
    } catch {
      // A value that is no JSON holds no region.
    }
  }
  for (const entry of Array.isArray(expression.layers) ? expression.layers : []) {
    const piece = isObject(entry) ? layerPiece(entry, fields) : null;
    if (piece) pieces.push(piece);
  }
  return pieces.length ? { pieces, op: "inside", enabled: true } : undefined;
}

/** The stored filter as the panel's rows and area. A row's id is its stored id. */
export function nodeFilterModel(filter: unknown, fields: Fields): FilterModel {
  if (storedAsCql(filter)) return readFilter(filter, undefined, fields);
  const all = expressionsOf(filter);
  if (!all) return { match: "all", rows: [] };
  const match = isObject(filter) && filter.op === "or" ? "any" : "all";
  const areaAt = all.findIndex(isAreaRow);
  const area = areaAt >= 0 ? readAreaRow(all[areaAt], fields) : undefined;
  const expressions = area ? all.filter((_, at) => at !== areaAt) : all;
  const rows = expressions.map((expression, at): FilterRow | CustomRow => {
    const id = expressionId(expression, at);
    const condition = expressionCondition(expression, fields);
    return condition
      ? { id, ...condition, enabled: true }
      : { id, cql: expressionCql(expression), enabled: true };
  });
  return { match, rows, ...(area && { area }) };
}

/** The area as its stored row. A layer is named by what the original row (or `layers`) knows of it. */
function areaExpression(
  area: FilterArea,
  original: Record<string, unknown> | undefined,
  layers: AreaLayerMeta | undefined
): FilterExpression | null {
  const own = area.pieces.filter((p) => p.kind !== "features" || p.source === REGION);
  const geometry = areaGeometry({ ...area, pieces: own });
  const references = area.pieces.flatMap((p) => (p.kind === "features" && p.source !== REGION ? [p] : []));
  if (!geometry && !references.length) return null;
  const known = new Map(
    (Array.isArray(original?.layers) ? original.layers : [])
      .filter(isObject)
      .flatMap((e) => (typeof e.layerId === "string" ? [[e.layerId, e] as const] : []))
  );
  const entries = references.map((piece) => {
    const before = known.get(piece.source);
    const meta = layers?.get(piece.source);
    const stored = before?.projectLayerId;
    const projectLayerId = meta?.projectLayerId ?? (typeof stored === "number" ? stored : undefined);
    const name = meta?.name ?? before?.name;
    let filter: JsonObject | undefined;
    if (piece.condition) filter = piece.condition.stored as JsonObject;
    else if (!piece.all && piece.column)
      filter = {
        op: "and",
        expressions: [
          {
            id: PICKED_ID,
            type: FilterType.Logical,
            attribute: piece.column,
            expression: "includes",
            value: piece.features.map((f) => f.id),
          },
        ],
      };
    return {
      layerId: piece.source,
      ...(projectLayerId !== undefined && { projectLayerId }),
      ...(typeof name === "string" && name && { name }),
      ...(filter && { filter }),
    };
  });
  return {
    id: AREA_ID,
    type: FilterType.Spatial,
    attribute: area.property ?? "geom",
    expression: "s_intersects",
    value: geometry ? JSON.stringify(geometry) : "",
    ...(entries.length && { layers: entries as FilterExpression["layers"] }),
    ...(geometry && { notes: areaNotes({ ...area, pieces: own }) }),
  };
}

/** A row as the stored row the workflow runner reads, or null while it is unfinished. */
function rowExpression(row: FilterRow, fields: Fields): FilterExpression | null {
  const type = typeIn(fields, row.field) ?? row.type;
  if (rowToCql(row, type, { orEmpty: true }) === null) return null;
  const expression = (value: FilterExpression["value"]): FilterExpression => ({
    id: row.id,
    type: FilterType.Logical,
    attribute: row.field,
    expression: row.op,
    value,
  });
  if (!takesValue(row.op)) return expression("");
  if (RANGES.has(row.op)) return expression([row.value, row.value2] as [string | number, string | number]);
  return expression(row.value as FilterExpression["value"]);
}

/** A row compared by what it filters, without its id and switch. */
const conditionKey = (row: FilterCondition) =>
  JSON.stringify([row.field, row.op, row.value ?? null, row.value2 ?? null]);

/** The rows as the step's filter in the shape it was stored in (rows of the old panel for a step without one), or
 * undefined for no row. A row switched off or unfinished is left out: the stored rows have no switch, and the runner
 * applies every row it is given. */
export function nodeFilterFrom(
  model: FilterModel,
  stored: unknown,
  fields: Fields,
  layers?: AreaLayerMeta
): NodeFilter | JsonObject | undefined {
  const active = model.rows.filter((row) => row.enabled);
  if (storedAsCql(stored)) return writeFilter({ ...model, rows: active }, fields).cql;
  const all = expressionsOf(stored) ?? [];
  const originalArea = all.find(isAreaRow);
  const originals = new Map(
    all.filter((e) => e !== originalArea).map((e, at) => [expressionId(e, at), e] as const)
  );
  const expressions: FilterExpression[] = [];
  // An area as it was stored goes back as it was; the rest is written again.
  if (model.area?.enabled) {
    const unchanged =
      originalArea && JSON.stringify(readAreaRow(originalArea, fields)) === JSON.stringify(model.area);
    const row = unchanged
      ? (originalArea as unknown as FilterExpression)
      : areaExpression(model.area, originalArea, layers);
    if (row) expressions.push(row);
  }
  for (const row of active) {
    const original = originals.get(row.id);
    if (isCustomRow(row)) {
      if (original) expressions.push(original as FilterExpression);
      continue;
    }
    const read = original ? expressionCondition(original, fields) : null;
    if (original && read && conditionKey(read) === conditionKey(row)) {
      expressions.push(original as FilterExpression);
      continue;
    }
    const written = rowExpression(row, fields);
    if (written) expressions.push(written);
  }
  return expressions.length ? { op: model.match === "any" ? "or" : "and", expressions } : undefined;
}

/** Whether the step filters at all: by a row, or by the area an older step's CQL holds. */
export function nodeHasFilter(filter: unknown): boolean {
  const model = nodeFilterModel(filter, {});
  return model.rows.length > 0 || !!model.area;
}

/** The CQL the step's filter filters by, for its previews (feature count, table, map); undefined for none. */
export function nodeFilterCql(filter: unknown, fields: Fields): JsonObject | undefined {
  return writeFilter(nodeFilterModel(filter, fields), fields).cql;
}

/** A layer whose features a step's area takes: its dataset and the stored condition on its features, if any. */
export interface AreaLayerRef {
  layerId: string;
  filter?: unknown;
}

/** The layers a step's area takes features of. The run reads them; a preview has to draw them first. */
export function areaLayerRefs(filter: unknown): AreaLayerRef[] {
  if (storedAsCql(filter)) return [];
  const row = (expressionsOf(filter) ?? []).find(isAreaRow);
  return (row && Array.isArray(row.layers) ? row.layers : []).flatMap((entry) =>
    isObject(entry) && typeof entry.layerId === "string" && entry.layerId
      ? [{ layerId: entry.layerId, ...(entry.filter !== undefined && { filter: entry.filter }) }]
      : []
  );
}

/** The points of the area's own regions and shapes, beside which its layers' features have to fit the filter. */
export function areaOwnPoints(filter: unknown): number {
  const area = nodeFilterModel(filter, {}).area;
  const own = area?.pieces.filter((p) => p.kind !== "features" || p.source === REGION) ?? [];
  return pointCount(own.flatMap((p) => p.polygons));
}

/** The CQL a preview filters by with the area's layers drawn as `polygons` (the features they hold, for every layer
 * together): what the run keeps, as a region. */
export function nodeFilterCqlWithLayers(
  filter: unknown,
  fields: Fields,
  polygons: PolygonCoords[]
): JsonObject | undefined {
  const model = nodeFilterModel(filter, fields);
  if (!model.area) return writeFilter(model, fields).cql;
  let placed = false;
  const pieces = model.area.pieces.map((piece): AreaPiece => {
    if (piece.kind !== "features" || piece.source === REGION) return piece;
    const own = placed ? [] : polygons;
    placed = true;
    return { ...piece, polygons: own };
  });
  return writeFilter({ ...model, area: { ...model.area, pieces } }, fields).cql;
}

/** A project layer's filter copied onto a dataset step (its active rows; the layer's notes stay with the layer): the
 * conditions and areas as the step's stored rows. A part no stored row says is left out: a nested group, an outside
 * area, and beside an area the alternatives of "match any" (the stored rows are all or any, never both). */
export function inheritedNodeFilter(cql: unknown): NodeFilter | undefined {
  const model = readFilter(cql, undefined, {});
  const rows = model.rows.flatMap((row): FilterExpression[] => {
    if (!isCustomRow(row)) return [rowExpression(row, {})].filter((e): e is FilterExpression => !!e);
    const area = row.cql;
    if (!isObject(area) || area.op !== "s_intersects" || !Array.isArray(area.args)) return [];
    const [geometry, shape] = area.args;
    if (!isObject(geometry) || typeof geometry.property !== "string" || !isObject(shape)) return [];
    return [
      {
        id: row.id,
        type: FilterType.Spatial,
        attribute: geometry.property,
        expression: "s_intersects",
        value: JSON.stringify(shape),
      },
    ];
  });
  const { area } = model;
  const geometry = area?.enabled && area.op === "inside" ? areaGeometry(area) : null;
  if (!area || !geometry) {
    return rows.length ? { op: model.match === "any" ? "or" : "and", expressions: rows } : undefined;
  }
  const inside: FilterExpression = {
    id: "area",
    type: FilterType.Spatial,
    attribute: area.property ?? "geom",
    expression: "s_intersects",
    value: JSON.stringify(geometry),
  };
  return { op: "and", expressions: [inside, ...(model.match === "any" && rows.length > 1 ? [] : rows)] };
}
