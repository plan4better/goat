# Workflow recipes: heatmaps

## Who lives within N minutes of places

For the share or number of residents within N minutes of the nearest of many
places, the heatmap is recommended and catchment areas are the other way
(SKILL.md, step 1; catchments.md); an area, one or a few start points, or a
departure window by public transport takes catchment areas. Residents come from
census points, joined onto the result (join) by default.

The heatmap gives each cell of the place the minutes to the nearest place,
then each resident point gets the minutes of the cell it lies in:

```json
{
  "name": "Residents within 5 minutes on foot of a stop",
  "steps": [
    {"id": "stops", "kind": "dataset", "label": "Stops", "layer": 12, "filter": {"area": "DE21"}},
    {"id": "people", "kind": "dataset", "label": "Residents", "layer": 13,
     "filter": {"area_layer": {"layer": 14, "where": [{"field": "ags", "op": "=", "value": "09162000"}]}}},
    {"id": "place", "kind": "dataset", "label": "Municipal boundary", "layer": 14,
     "filter": {"where": [{"field": "ags", "op": "=", "value": "09162000"}]}},
    {"id": "heat", "kind": "tool", "tool": "heatmap_closest_average", "label": "Walking time to the nearest stop",
     "settings": {"routing_mode": "walking", "show_advanced": true, "opportunity_1_n_destinations": 1}},
    {"id": "join", "kind": "tool", "tool": "join", "label": "Walking time of each resident point",
     "settings": {"use_spatial_relationship": true, "use_attribute_relationship": false,
                  "spatial_relationship": "intersects", "join_type": "left",
                  "join_operation": "one_to_one", "add_join_fields": true,
                  "join_fields": ["total_accessibility"], "field_naming": "original"}},
    {"id": "save_heat", "kind": "export", "name": "Walking time to the nearest stop"},
    {"id": "save_people", "kind": "export", "name": "Residents and their walking time to a stop"}
  ],
  "connections": [
    {"from": "stops", "to": "heat", "input": "opportunity_layer_1_id"},
    {"from": "place", "to": "heat", "input": "reference_area_layer_id"},
    {"from": "people", "to": "join", "input": "target_layer_id"},
    {"from": "heat", "to": "join", "input": "join_layer_id"},
    {"from": "heat", "to": "save_heat"},
    {"from": "join", "to": "save_people"}
  ]
}
```

- The reference area (`reference_area_layer_id`, with `show_advanced` true) is
  a polygon of the place: a project layer of its boundary or its districts,
  else the country's municipalities or districts from the catalog search
  (SKILL.md, step 3). Filter such a layer to the place with a `where` on its
  official code field, never with `filter.area`, which keeps every neighbour
  touching its border too. On foot, by bicycle, pedelec or car the run then has
  no budget (leave `opportunity_1_max_cost` out): it computes only the place's
  hexagons, each with its real minutes, and keeps only the destinations within
  its reach: 45 minutes at the mode's speed in a straight line around it (by
  car 90 minutes at 50 km/h). Only those count toward the 50,000 a run takes,
  and the check leaves that count to the run. The destinations keep their margin (SKILL.md, The draft, dataset).
  The residents keep only the points inside the place (`filter.area_layer`,
  the same layer and `where` as the reference area), so they add up to its
  census total. By public transport the reference area only cuts the result;
  the budget and the destination limit stay.
- A part of the place far from the rest (an island or an exclave many
  kilometres off) does not belong in the reference area: it widens the area a
  run on foot or by bicycle must cover, and can stop the run. A reference area
  whose `extent` (project_get_layers) is much wider than the place shows such a
  part. Leave such a part out of the reference area: on a layer that holds it as
  a feature of its own (the place's quarters or statistical areas, when the
  boundary or a district holds it together with the rest), a `where` with `!=`
  on its code or name field drops it. Say in the answer which part was left out;
  per district (Shares per district), say too that its residents stay in its
  district's total.
- The heatmap writes one row per hexagon of the reference area (per hexagon
  reached within `opportunity_1_max_cost` without one), with
  `total_accessibility`, the minutes to the nearest place, in whole minutes,
  empty where none is reached. A hexagon is about 1.3 ha on foot, 9 ha by
  bicycle, pedelec or public transport and 63 ha by car, and counts as reached
  when one street in it is. The join (left, `intersects`) gives each census
  point the `total_accessibility` of its hexagon and keeps every point: the
  saved points answer the numbers and show on the map where the people
  reached, and those not reached, live.
- Read it with project_group_statistics: the sum of `einwohner` over the
  saved residents, filtered `total_accessibility` `<=` the limit, with
  `share_of` the same layer without a filter: it holds all the place's
  residents, reached or not (empty minutes). One run answers every limit, each
  holding the hexagons under it plus half a minute.
- Without a polygon of the place, the heatmap runs without a reference area
  and the residents keep the place by `filter.area` (a region): `share_of` the
  saved residents without a filter, and `opportunity_1_max_cost` set to the
  largest limit, or to the one limit, which then holds no half minute.
- Places in several layers (bus, tram and rail stops): merge them into one
  layer (merge) first. Given several opportunity layers, the heatmap averages
  their times; it never takes the nearest of them all.

## Shares per district

The share of residents in reach per district (or other named areas) counts the
census points by the district they lie in, for both: all of them, and those in
the reached cells or areas. The districts are the heatmap's reference area,
its cells are cut by the districts (intersection) and the residents summed per
piece; all residents are summed per district. A SQL step joins the two sums
into one row per district with the share, the layer the map shows (the
styling skill draws it as the main layer); the heatmap is saved whole, as the
detail, never the cut pieces:

```json
{
  "name": "Residents within 10 minutes on foot of a supermarket, per district",
  "steps": [
    {"id": "shops", "kind": "dataset", "label": "Supermarkets", "layer": 12, "filter": {"area": "DE21"}},
    {"id": "people", "kind": "dataset", "label": "Residents", "layer": 13, "filter": {"area": "DE212"}},
    {"id": "districts", "kind": "dataset", "label": "Districts", "layer": 15},
    {"id": "heat", "kind": "tool", "tool": "heatmap_closest_average", "label": "Walking time to the nearest supermarket",
     "settings": {"routing_mode": "walking", "show_advanced": true, "opportunity_1_n_destinations": 1}},
    {"id": "cut", "kind": "tool", "tool": "intersection", "label": "Cells per district",
     "settings": {"field_naming": "original"}},
    {"id": "reached", "kind": "tool", "tool": "aggregate_points", "label": "Residents per cell and district",
     "settings": {"area_type": "polygon",
                  "column_statistics": [{"operation": "sum", "field": "einwohner"}]}},
    {"id": "all", "kind": "tool", "tool": "aggregate_points", "label": "Residents per district",
     "settings": {"area_type": "polygon",
                  "column_statistics": [{"operation": "sum", "field": "einwohner"}]}},
    {"id": "share", "kind": "tool", "tool": "custom_sql", "label": "Share per district",
     "settings": {"sql_query": "WITH d AS (SELECT district_id, ANY_VALUE(name) AS name, ST_Union_Agg(geometry) AS geometry, SUM(einwohner_sum) AS residents FROM input_1 GROUP BY district_id), r AS (SELECT district_id, SUM(einwohner_sum) FILTER (WHERE total_accessibility <= 5) AS reached_5, SUM(einwohner_sum) FILTER (WHERE total_accessibility <= 10) AS reached_10 FROM input_2 GROUP BY 1) SELECT d.*, COALESCE(r.reached_5, 0) AS reached_5, COALESCE(r.reached_10, 0) AS reached_10, ROUND(100.0 * COALESCE(r.reached_10, 0) / NULLIF(d.residents, 0), 1) AS share_10_pct FROM d LEFT JOIN r USING (district_id)"}},
    {"id": "save_heat", "kind": "export", "name": "Walking time to the nearest supermarket"},
    {"id": "save_share", "kind": "export", "name": "Residents within 10 minutes of a supermarket, per district"}
  ],
  "connections": [
    {"from": "shops", "to": "heat", "input": "opportunity_layer_1_id"},
    {"from": "districts", "to": "heat", "input": "reference_area_layer_id"},
    {"from": "heat", "to": "cut", "input": "input_layer_id"},
    {"from": "districts", "to": "cut", "input": "overlay_layer_id"},
    {"from": "cut", "to": "reached", "input": "area_layer_id"},
    {"from": "people", "to": "reached", "input": "source_layer_id"},
    {"from": "districts", "to": "all", "input": "area_layer_id"},
    {"from": "people", "to": "all", "input": "source_layer_id"},
    {"from": "all", "to": "share", "input": "input_layer_1_id"},
    {"from": "reached", "to": "share", "input": "input_layer_2_id"},
    {"from": "heat", "to": "save_heat"},
    {"from": "share", "to": "save_share"}
  ],
  "notes": [
    {"id": "why", "near": ["share"],
     "text": "One row per district: residents, reached within 5 and 10 minutes, and the share within 10 minutes.\n\nNo standard tool divides one sum by another, so this step is SQL."}
  ]
}
```

- `district_id` and `name` stand for the districts' own number and name
  fields (project_get_fields); the intersection writes them under their own
  name (`<field>_2` when the heatmap carries one of that name). Group by the
  number, not the name: a district in
  several parts has several rows, and `ST_Union_Agg` makes them one.
- One run answers every limit asked: one `reached_<limit>` column per limit
  (`FILTER (WHERE total_accessibility <= <limit>)`), the share for the limit
  the question names. Catchment areas: the band field in place of
  `total_accessibility` (`cost_step = 15`); a buffer or a single band: no
  FILTER. A rate the same way: stops per 10,000 residents is
  `10000.0 * stops / NULLIF(residents, 0)`, green space per resident
  `area_m2 / NULLIF(residents, 0)`.
- Read the saved share layer: one row per district (project_sample_features,
  or project_group_statistics group_by the name). Shares between 0 and 100 %,
  `residents` adding up to the place's census total.
- Catchment areas: the catchment in place of the heatmap, without the reference
  area, and the band field in the SQL step (catchments.md, Bands per district).
- Never take the reached residents from cells or areas spread over the
  districts by area share (aggregate_polygon with
  `weighted_by_intersecting_area`) against census points per district: the two
  assignments differ, every district near a boundary is off, and some pass
  100 %.
- Areas counted or summed per district (cells, statistical areas, gaps): an area
  on a district boundary lies in both. Count each area once, in the district
  its centroid lies in: centroid on the areas, then aggregate_points with those
  points as `source_layer_id` and the districts as `area_layer_id`; each point
  keeps its area's fields, so `column_statistics` counts the areas or sums one
  of their fields. A centroid can fall outside a concave area, which then
  counts in its neighbour; say so when it matters. Otherwise say that areas on
  a boundary count in both. Square
  metres per district from the intersection's pieces need neither: each piece
  lies in one district. Residents per district never go through cells: count
  the census points themselves (Shares per district).

## Access everywhere: a heatmap

heatmap_closest_average gives each grid cell the average travel time to its
nearest destinations; heatmap_gravity weighs destinations by how far and how large
they are. A 15-minute city check is a heatmap_closest_average with one opportunity
per kind of destination (up to three), each with `max_cost` 15.

```json
{
  "name": "Everyday needs within 15 minutes on foot",
  "steps": [
    {"id": "shops", "kind": "dataset", "label": "Supermarkets", "layer": 12},
    {"id": "schools", "kind": "dataset", "label": "Schools", "layer": 14},
    {"id": "heat", "kind": "tool", "tool": "heatmap_closest_average", "label": "Walking time to everyday needs",
     "settings": {"routing_mode": "walking",
                  "opportunity_1_max_cost": 15, "opportunity_1_n_destinations": 1,
                  "opportunity_2_max_cost": 15, "opportunity_2_n_destinations": 1}},
    {"id": "save", "kind": "export", "name": "Walking time to everyday needs"}
  ],
  "connections": [
    {"from": "shops", "to": "heat", "input": "opportunity_layer_1_id"},
    {"from": "schools", "to": "heat", "input": "opportunity_layer_2_id"},
    {"from": "heat", "to": "save"}
  ]
}
```

- heatmap_gravity takes per opportunity `max_cost`, `sensitivity` and
  `potential_type` (`constant`, `field` or `expression`, with
  `potential_constant`, `potential_field`, a field of that opportunity's layer, or
  `potential_expression`), and `decay` for the whole heatmap.

## Places per person: 2SFCA

When the question is about capacity, not only distance (too few Kita places,
school seats, doctors or beds for the people around them), use heatmap_2sfca
(two-step floating catchment). Each facility's places are shared among the
demand within reach, and each cell gets the places per person it can reach,
so a short walk to a full Kita still counts as short supply. Reachability
alone ("how far is the nearest Kita") stays heatmap_closest_average. Places
per person for each district or area, with no walk or travel time in the
question, is no 2SFCA and needs no card about it: sum the places and the
demand per area and divide (the ratio in a SQL step, custom-sql.md).

```json
{
  "name": "Kita places per child within 10 minutes on foot",
  "steps": [
    {"id": "kitas", "kind": "dataset", "label": "Kitas", "layer": 12},
    {"id": "children", "kind": "dataset", "label": "Children under 6", "layer": 13,
     "filter": {"area_layer": {"layer": 15}}},
    {"id": "place", "kind": "dataset", "label": "Town boundary", "layer": 15},
    {"id": "sfca", "kind": "tool", "tool": "heatmap_2sfca", "label": "Kita places per child",
     "settings": {"routing_mode": "walking", "two_sfca_type": "twosfca", "demand_field": "under_6",
                  "opportunity_1_max_cost": 10, "opportunity_1_potential_type": "field",
                  "opportunity_1_potential_field": "places"}},
    {"id": "join", "kind": "tool", "tool": "join", "label": "Places per child at each census point",
     "settings": {"use_spatial_relationship": true, "use_attribute_relationship": false,
                  "spatial_relationship": "intersects", "join_type": "left",
                  "join_operation": "one_to_one", "add_join_fields": true,
                  "join_fields": ["total_accessibility"], "field_naming": "original"}},
    {"id": "save", "kind": "export", "name": "Kita places per child"},
    {"id": "save_children", "kind": "export", "name": "Children and their Kita places per child"}
  ],
  "connections": [
    {"from": "kitas", "to": "sfca", "input": "opportunity_layer_1_id"},
    {"from": "children", "to": "sfca", "input": "demand_layer_id"},
    {"from": "place", "to": "sfca", "input": "reference_area_layer_id"},
    {"from": "children", "to": "join", "input": "target_layer_id"},
    {"from": "sfca", "to": "join", "input": "join_layer_id"},
    {"from": "sfca", "to": "save"},
    {"from": "join", "to": "save_children"}
  ]
}
```

- Demand: `demand_layer_id` with `demand_field`, the people who need it, such
  as the census age group (children under 6 for Kitas, under 3 for Krippen).
- Supply: `potential_type` `field` with `potential_field`, the capacity field of
  the facilities (places, seats). The tool's own default is a constant 1000 per
  facility, so never leave it out. Without a capacity field, say so plainly, use
  `potential_type` `constant` with `potential_constant` 1 (facilities per
  person, a relative index, not places), and ask for the capacity list.
- `two_sfca_type`: `twosfca` counts every facility within `max_cost` alike;
  `e2sfca` weighs nearer ones more.
- The result field `total_accessibility` is places per person. The census
  points are joined onto the cells, as residents are (Who lives within N
  minutes of places), so the answer counts people, never cells.
- The place's own ratio is all places over all demand: project_group_statistics,
  the sum of the capacity field of the facilities in the place over the sum of
  the demand field of the saved points. Never 1.0 or another round number
  unless that is the ratio: Krippe places reach far fewer than one child in
  two. Name it ("0.26 Krippe places per child under 3 in Landsberg").
- Read the saved points: the sum of the demand field with
  `total_accessibility` under the ratio (short supply) and empty (no facility
  in reach), each as a share of all.
- Style the cells in manual classes with the ratio as a break: below it warm
  (short supply), above it cool.
