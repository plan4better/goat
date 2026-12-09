# Map changes and variants

The longer parts of the map tools and of named styles: filters, areas, groups,
the view, and a new style or variants. Take ids from project_get_layers.

## Filters, areas, groups and the view

- **Filters.** project_get_layers shows a layer's `filter` as numbered `rows`
  in words, with `match` (`all` or `any`). Read the field's values first
  (project_field_statistics), then send one `filter` operation per layer with
  row operations: `add` conditions, `replace` or `remove` a row by its
  number, `set_match`, `clear`. "Also leave out the parks" adds a row. A
  change numbers the rows anew: read project_get_layers again before the
  next change. A row that reads "custom" is an expression you cannot read:
  leave it, or remove it when the user asks. A switched-off row (`on` false)
  stays. Say how many features the filter keeps now (`count_before`,
  `count_after`).
- **Areas.** A filter's `area`, beside `rows`, keeps what lies inside a
  place (`outside`: outside it): `regions` (a place name: its id from
  catalog_find_region first), `features_of` (features of another polygon
  layer, picked by a `filter`: "only inside these districts"), `view` ("only
  what I see"). `add` keeps the area there is, switched off if it was;
  without it the new area replaces it, switched on. Never guess coordinates;
  a shape is the user's to draw. `"area": "clear"` removes the area, the row
  `clear` keeps it.
- **Groups.** A group this call adds has no id yet: later operations name it
  `"new:<index>"`, the index of its `add_group` in `operations`, from 0.
- **The view.** `set_view` takes `center` and `zoom`, or
  `fit_layer_project_id` to frame a layer, and `mode` (`2d`, `3d`) with a
  `pitch`. The view is the user's own: nothing is saved, the dock's undo
  button does not take it back, and the page shows a way back. Change it when
  the user asks to go somewhere or to see something, or when your change
  would not show otherwise (heights need 3D). Never move the view in place of
  something you could not do.

<!-- call: map_update -->
```json
{"operations": [{"op": "set_layer", "layer_project_id": 12, "visible": false}, {"op": "set_basemap", "basemap_id": "dark"}, {"op": "set_view", "fit_layer_project_id": 13}]}
```

<!-- call: map_update -->
```json
{"operations": [{"op": "add_group", "name": "Public transport"}, {"op": "move", "item": {"type": "layer", "id": 13}, "group_id": "new:0"}, {"op": "move", "item": {"type": "layer", "id": 14}, "group_id": "new:0", "after": {"type": "layer", "id": 13}}]}
```

<!-- call: map_update -->
```json
{"operations": [{"op": "filter", "layer_project_id": 13, "rows": [{"do": "add", "conditions": [{"field": "category", "op": "!=", "value": "park"}]}], "area": {"regions": ["DE212"]}}]}
```

<!-- call: map_update -->
```json
{"operations": [{"op": "filter", "layer_project_id": 12, "rows": [{"do": "replace", "row": 1, "condition": {"field": "population", "op": ">=", "value": 5000}}, {"do": "remove", "row": 3}]}]}
```

<!-- call: map_update -->
```json
{"operations": [{"op": "filter", "layer_project_id": 14, "area": {"features_of": {"layer_project_id": 12, "filter": {"conditions": [{"field": "name", "op": "in", "value": ["North", "Harbour"]}]}}}}, {"op": "filter", "layer_project_id": 15, "area": {"view": true}}]}
```

<!-- call: map_update -->
```json
{"operations": [{"op": "add_group", "name": "Public transport"}, {"op": "move", "item": {"type": "layer", "id": 13}, "group_id": "new:0"}, {"op": "move", "item": {"type": "layer", "id": 14}, "group_id": "new:0", "after": {"type": "layer", "id": 13}}]}
```

<!-- call: map_update -->
```json
{"operations": [{"op": "filter", "layer_project_id": 13, "rows": [{"do": "add", "conditions": [{"field": "category", "op": "!=", "value": "park"}]}], "area": {"regions": ["DE212"]}}]}
```

<!-- call: map_update -->
```json
{"operations": [{"op": "filter", "layer_project_id": 12, "rows": [{"do": "replace", "row": 1, "condition": {"field": "population", "op": ">=", "value": 5000}}, {"do": "remove", "row": 3}]}]}
```

<!-- call: map_update -->
```json
{"operations": [{"op": "filter", "layer_project_id": 14, "area": {"features_of": {"layer_project_id": 12, "filter": {"conditions": [{"field": "name", "op": "in", "value": ["North", "Harbour"]}]}}}}, {"op": "filter", "layer_project_id": 15, "area": {"view": true}}]}
```

## A new style or variants

Only when the user asked for one in words (Edit in place).

- **A new named style**: `new_style` with a `name` (what it shows, in the
  user's language), `asked` (the user's words that asked for it, word for
  word) and `start`: `current` copies the style the layer draws, `empty` is a
  plain symbol. Send the operations that change it. The map draws it, and the
  style before stays in the layer's style list.
- **Variants**, as many as asked, three at most, that differ in something the
  user can name (the palette family, classes or a smooth ramp, labels):
  1. Create the first with `new_style`; it becomes active.
  2. Create each other one with `new_style` and `"make_active": false`. Its
     `start` `current` is now the first variant: send only the difference.
  3. Ask with ask_user: at most two short sentences, then one card with the
     question "Which style should the map show?" and one option per style:
     its value `use_style:<style_id>` (the `style_id` its call answered), its
     description what it shows and that the other style stays in the style
     list (you cannot delete a style), the active one recommended. Then end
     your answer.
  4. When the user has picked a style that is not the active one, make it
     active with map_update: one `set_layer` operation with the layer's
     `layer_project_id` and the picked id as `active_style_id`. Then tell them
     which style is active now and that the others are in the layer's style
     list.
- **The tenth style.** A layer takes 10 styles, the active one plus `others`.
  With 10, a new one is refused, and the refusal says how to ask in one card
  which style to replace: follow it.

<!-- layer: polygon -->
```json
{"layer_project_id": 12, "new_style": {"name": "Density in classes", "asked": "as a new style", "start": "current"}, "operations": [{"op": "set", "path": "/classify", "value": [{"field": "density", "method": "quantile", "count": 5, "palette": "colorbrewer:YlOrRd"}]}]}
```
