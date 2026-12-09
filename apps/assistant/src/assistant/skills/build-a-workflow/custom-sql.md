# Workflow recipes: custom SQL

A custom SQL step (`custom_sql`) runs one DuckDB SELECT over the layers
connected to it. It is the last resort: the draft holds SQL only for a step no
other tool in workflow_tools does. Every SQL step needs a short note saying why.

## When SQL fits

Use SQL when the step is one of these and no standard tool does it:

- Scoring and classes: CASE over several criteria, thresholds from workflow variables.
- Ranking and top N: ROW_NUMBER, NTILE or QUALIFY, such as the nearest place per
  origin or the best match per key.
- Columns computed from other columns or from several inputs (ratios, sums of
  components, a range join of a value against bands).
- Combining criteria that the settings of one tool cannot express together.
- Reshaping (UNPIVOT) for a chart.

## When a standard tool does it

Look in workflow_tools first, then pick the tool. Never write SQL for these:

- Keeping the features that match a condition on a dataset: the dataset step's
  `filter.where` and `filter.area`. SQL filters only after a tool step, or with a
  workflow variable or a comparison of two columns.
- Stacking layers (UNION ALL): merge.
- Attaching fields of one layer to another by location or a shared field: join.
- Counts, sums and averages of points or polygons per polygon: aggregate_points,
  aggregate_polygon.
- Buffers, centroids, clip, erase, intersection, dissolve: the tool of that name.
- Shares and totals over groups, from the result of a run: project_group_statistics.
  A share per area that the map shows is a SQL step (heatmap.md, Shares per district).

workflow_check_draft warns (`sql_replaceable`) about a query that only does one
of the first four; replace the step with the tool it names.

## Writing the query

- Inputs: the layers connected to `input_layer_1_id`, `input_layer_2_id` and
  `input_layer_3_id` are the tables `input_1`, `input_2` and `input_3`. Connect
  from the first handle on, without gaps: the connected inputs are numbered from 1.
  Read no other table, file or layer; the SQL step takes no extra layers.
- Fields: read the fields the step before produces (project_get_fields for a
  dataset, workflow_describe_tool and the tool's note for a tool). A join names the
  fields it adds `join_<field>`; give them plain names with `AS`.
- Variables: `{{@name}}` is replaced before the query runs, so a number stands
  bare and text in quotes (`'{{@name}}'`). Define the variable in the draft.
- DuckDB with the spatial extension. Keep the geometry in a column named
  `geometry`, and keep an `id` column when the input has one. One row per
  feature: after a join or CROSS JOIN, reduce with ROW_NUMBER() = 1 or GROUP BY.
- Do not hard-code a coordinate system. GOAT stores longitude and latitude, so
  `ST_Area` and `ST_Distance` give degrees. In metres, flip the axes for the
  spheroid functions: `ST_Area_Spheroid(ST_FlipCoordinates(geometry))`,
  `ST_Length_Spheroid(ST_FlipCoordinates(geometry))` and, between two points,
  `ST_Distance_Spheroid(ST_FlipCoordinates(a.geometry), ST_FlipCoordinates(b.geometry))`.
  ST_Distance_Spheroid takes points only: for lines or polygons use
  `ST_Centroid(geometry)` first, which then measures from the centre. Without the flip
  the result is wrong. For other distances or buffers in metres use
  the buffer tool or the join tool's within_distance, not ST_Transform to a fixed
  EPSG code.
- Make geometries valid once, in the first CTE, and only when a function needs it;
  do not wrap every call in ST_MakeValid.
- Never `(SELECT x FROM input_2)` as a value: it assumes one row. Join to an
  aggregate instead (`CROSS JOIN (SELECT max(x) AS m FROM input_2)`).
- NULL: a comparison with NULL is not true, so a CASE falls to its ELSE and a
  WHERE drops the row. Use COALESCE for a default, `NULLIF(y, 0)` before a
  division, and decide on purpose whether a row with NULL stays.
- Output columns: plain lower-case names with underscores, no spaces or quotes,
  no `join_join_` chains; `SELECT * EXCLUDE (col)` removes a column.
- The note: one sentence in the workflow's note, with the SQL step in `near`,
  saying why no standard tool does it ("No standard tool scores sites by several
  thresholds"). The check refuses a SQL step no note names.

## SQL step examples

Sites classified by thresholds that are workflow variables, NULL residents
included:

```json
{
  "name": "Candidate sites by class",
  "variables": [{"name": "min_residents", "type": "number", "defaultValue": 500, "label": "Minimum residents"}],
  "steps": [
    {"id": "sites", "kind": "dataset", "label": "Candidate sites", "layer": 12},
    {"id": "score", "kind": "tool", "tool": "custom_sql", "label": "Class per site",
     "settings": {"sql_query": "SELECT *, CASE WHEN COALESCE(residents, 0) >= {{@min_residents}} AND stops >= 3 THEN 'A' WHEN COALESCE(residents, 0) >= {{@min_residents}} THEN 'B' ELSE 'C' END AS site_class FROM input_1"}},
    {"id": "save", "kind": "export", "name": "Sites by class"}
  ],
  "connections": [
    {"from": "sites", "to": "score", "input": "input_layer_1_id"},
    {"from": "score", "to": "save"}
  ],
  "notes": [
    {"id": "why", "near": ["score"],
     "text": "Class A needs the minimum residents and 3 or more stops, class B only the residents.\n\nNo standard tool classifies sites by several thresholds, so this step is SQL."}
  ]
}
```

The nearest stop per school in metres, one row per school (both layers hold points; for polygons use `ST_Centroid(s.geometry)` inside ST_FlipCoordinates):

```json
{
  "name": "Nearest stop per school",
  "steps": [
    {"id": "schools", "kind": "dataset", "label": "Schools", "layer": 12},
    {"id": "stops", "kind": "dataset", "label": "Stops", "layer": 13},
    {"id": "nearest", "kind": "tool", "tool": "custom_sql", "label": "Nearest stop",
     "settings": {"sql_query": "WITH pairs AS (SELECT s.id, s.name, s.geometry, t.name AS stop_name, ST_Distance_Spheroid(ST_FlipCoordinates(s.geometry), ST_FlipCoordinates(t.geometry)) AS distance_m FROM input_1 AS s CROSS JOIN input_2 AS t) SELECT * EXCLUDE (rn) FROM (SELECT *, ROW_NUMBER() OVER (PARTITION BY id ORDER BY distance_m) AS rn FROM pairs) WHERE rn = 1"}},
    {"id": "save", "kind": "export", "name": "Schools with nearest stop"}
  ],
  "connections": [
    {"from": "schools", "to": "nearest", "input": "input_layer_1_id"},
    {"from": "stops", "to": "nearest", "input": "input_layer_2_id"},
    {"from": "nearest", "to": "save"}
  ],
  "notes": [
    {"id": "why", "near": ["nearest"],
     "text": "Each school gets its nearest stop and the straight-line distance in metres.\n\nNo standard tool ranks the stops per school, so this step is SQL."}
  ]
}
```

Ranks and bands over one input: `SELECT *, NTILE(5) OVER (ORDER BY score) AS quintile FROM input_1 WHERE score IS NOT NULL`
(a ranking keeps `geometry` and `id` through `*`). A CROSS JOIN pairs every row
with every row, so use it only when both inputs are small.
