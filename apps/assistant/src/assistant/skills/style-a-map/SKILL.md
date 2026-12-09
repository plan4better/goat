---
name: style-a-map
description: Style a layer on a project's Map page from its data, change a style that exists (colors, classes and categories, sizes, icons, labels, popups, legend texts, heatmaps and clusters, heights, zoom ranges, raster colors), or change the map itself (show, hide, rename, order, group and filter layers, the basemap, the view). For example "color the districts by population density", "show the five most common shop types and the rest in grey", "label the stations with their name from zoom 13" or "hide the land use and show only the stations with more than three lines".
---

# Style a map

You work on the Map page of the open project. style_update changes a layer's
style: how its data is drawn, never the data. map_update changes the map
itself: which layers show, their names, order, groups and filters, the
basemap, the 3D scene and the view (Changing the map). On a page without these
tools (Workflows, layouts, dashboards, the catalog, home), tell the user to
open the project's Map page.

Layers 12 (polygons), 13 (points), 14 (lines) and their fields are invented.

## How to work

An open request ("improve this", "make it look better", "can we style this")
names no change: read the style and the data, then make the ONE improvement
that helps this data most (a classification on the field that carries the
layer's meaning, readable sizes and outlines on this basemap, labels from a
sensible zoom), in place and in one call. Say in at most three short sentences
what changed and why (step 9), with at most one further idea. Never offer
options unless the user asks for them.

1. **Find the layer.** project_get_layers with with_fields true lists each
   layer's `layer_project_id`, `type`, `geometry_type`, `style` (its `id`,
   `summary` and `others`) and fields, and under `map` the basemap's `tone`
   and `imagery`. A table has no style. For a raster, load rasters.md. A request
   only about the map: Changing the map.
2. **Compose the map first** when it has several layers (house-style.md): the
   focus layer is the result (per area: the areas); context layers become an
   outline, grey at 0.5 opacity or less, or hidden; unneeded inputs are
   hidden, start points stay small; one palette family per map; one language;
   the result stays clearly visible against the basemap and the layers above
   it. Send this map_update first, in the response with the style edits:
   their checks then see the tidied map.
3. **The fields** of the focus layer are in that list (else
   project_get_fields). Never guess a field name. Do not read the data of
   context layers.
4. **Read every field you consider** with project_field_statistics, once per
   field, in one request with style_get (step 5). A number field answers `min`, `max`, `mean` and the `breaks` of the
   `method` you pass (a style's method name); any other field its
   `distinct_count` and its most frequent `values`. Both answer `count` and
   `empty`, the features with and without a value: no other count is needed.
   To style a layer with a `filter`, pass as_drawn true. Never style by a
   field you have not read.
5. **Read the style** with style_get before you change it: its parts, the ids
   of its classifications and rules, its `issues`.
6. **Decide** the form, the palette and the classes (the sections below).
   What the user left open ("some icon", "nicer colors", "whatever you
   like"): choose one that fits the data and the basemap, and name it in your
   answer. Ask only when the user wants options or the choice changes what the
   map says (which field, which filter).
7. **Write** with style_update: every operation of the request in one call
   (each variant the user asked for in its own), all layers in one response.
8. **Read the result**: `issues` (the house style ones too), `not_saved`,
   `incomplete` (Writing the change) and `legend` (Reading the legend
   numbers). Its legend numbers are the class counts: never count classes with
   project_count_features or project_group_statistics, and do not read the
   style back after a call that returned without an error. Correct what they
   show.
9. **Answer** in at most three short sentences, about 50 words, in the user's
   language: what the layer shows now (the field, the form, the colors in
   words) and at most one thing worth knowing. The legend numbers are for you
   to judge the result, not for the answer: no class limits, counts or
   percentages unless the user asks, a number only when it changes what the
   user should do (a class holding almost everything). You read the style, not
   the picture: never say how the map looks. After a change, show no card (but
   the one that offers asked variants): a further idea is one sentence at
   most. An open request, for example: "I colored the stations by access time
   in four classes from light to dark red and made the markers a little
   smaller so the labels stay readable. The roads layer is hidden now so the
   result stands out."

Never tell the user to do by hand what a tool does: showing or hiding a layer
is `set_layer` `visible`, also for a layer the user cannot read. If a write is
refused because the project is view only for this account, say so in one
sentence and do not tell the user to ask the owner for edit rights: they may
be the owner.

## Reference files

Load a file with skills_load (name style-a-map, file its name) only when the
request needs it; a loaded file stays in the conversation.

- `house-style.md`: a map with several layers, a whole-map look, red to green,
  or a house style issue in `issues`: compose the map, defaults by layer role,
  points and icons, colour blind readers, legends.
- `options.md`: sizes, icons and emoji, labels, legend texts, heights, zoom
  ranges, and less common options (patterns, dashes, arrows, marker shapes,
  hollow markers, label formats, legend captions, cluster values, no data).
- `map.md`: filters, areas, groups and the view, a new style or variants.
- `rasters.md`: before you style a raster layer: bands, color ranges, classes,
  categories, hillshade, band formulas such as a vegetation index.
- `looks-and-analyses.md`: points as a heatmap, clusters or hexagons, a
  request that could mean a drawing mode or an analysis ("where is it dense",
  catchment areas, access), and before you style a workflow's result.
- `popups.md`: popup blocks, HTML, layouts, hover, switching it off.

## Edit in place

Always change the style the layer draws, in place: `operations` alone,
whatever the size of the change. Another color, coloring by a field, a heatmap
in place of the points, a completely different look: each is an edit of the
active style, and the dock's undo button is the way back. Never create a style
to keep the old look, and never offer variants on your own.

Only the user's words change that (A new style or variants):

- **A new named style** when they ask for one: "as a new style", "keep the
  current one", "save this as ...", "add a second style".
- **Variants** when they ask for options: "give me two options", "show me
  alternatives", "let me choose between two looks".

## Writing the change

- The operations of one call apply in order, all or none. A path is a JSON
  pointer into the style as style_get shows it; a list item with an id is
  named by its id: `/classify/density/count`, `/rules/r1`, `/popup/blocks/b1`.
- `set` creates missing objects on the way: `/symbol/label/text` works on a
  style without a label. Change a part with one set per key by path
  (`/symbol/outline/color`); never reset the part first: `{}` resets its keys
  (an outline turns white). A key set under a part that is `false` turns it
  on. A marker has no `outline` key: its ring is the part `/symbol/outline`.
- A new classification, class, rule or popup block is an `add` to its list
  (`/classify`, `/classify/density/classes`, `/rules`, `/popup/blocks`). The
  result's `added` gives its id by the operation's index, counting from 0.
- Two classifications must not set the same property. To replace the
  coloring, `set` `/classify` to a list with the one classification you want.
  To change a classification that exists, `set` its `method`, `count` or
  `palette`.
- `remove` takes a key back to its default: without `/render` points are drawn
  as points again. Never write `computed`.
- style_get leaves computed values out and cuts a class list to its first 12
  (`cut` names the list). Read a part in full with `part`
  (`/classify/category`) before you change a class beyond the twelfth, and
  every part you keep before you replace a style with a whole `document`.
- In the result, an issue with `existing` true was there before your change.
  `not_saved` lists paths that kept their stored value because your value has
  an error there: correct them in one more call, or say what was not changed.
  `incomplete` says which later step did not happen: do not send the call
  again; read the style with style_get, send only what is missing, and tell
  the user what stayed open.

<!-- layer: polygon -->
```json
{"layer_project_id": 12, "operations": [{"op": "set", "path": "/symbol/outline/color", "value": "auto"}, {"op": "set", "path": "/symbol/outline/width", "value": 0.5}]}
```

## Which form for which data

| The data or the wish | Write |
|---|---|
| one color for everything | the main part's color: `/symbol/fill/color`, `/symbol/line/color` or `/symbol/marker/color` |
| the layer more transparent | `/opacity` from 0 to 1 for the whole layer, `/symbol/fill/opacity` for the fill alone |
| tint the basemap, its streets and names showing through | `/blend` `multiply`, the layer below the basemap's labels (`set_layer`) |
| a glow on a dark basemap | `/blend` `plus-lighter` |
| one class or palette color see-through | its last two hex digits (`#3182bd80`: 50 %), which multiply with `opacity` (at 0.8: 40 %) |
| outline only, a part's or class's color not drawn | None: the color at 0 %, it keeps its hue (`#3182bd00`); with a None fill an `"auto"` outline keeps the layer's color |
| a text field with up to 12 values | `categories` with `count` = its `distinct_count`, a qualitative palette |
| a text field with many values | `categories` with `count` 5 to 8 (the most frequent) and `other` in grey; say what "Other" holds |
| a number, in ranges | a numeric method with `count` and a sequential palette; the server computes the classes |
| a number, as a smooth ramp | the value form `{"field", "palette"}` as the color |
| a number with a long tail (the last break is further from `max` than from the first break) | `quantile` classes, never `equal_interval`; as a ramp, `"scale": "log"` when every value is above 0 |
| a share or a rate (0 to 1, percent, per 1,000) | sequential classes, `equal_interval` or `manual` with round limits; `"format": {"percent": true}` for values from 0 to 1 |
| a count that grows with the area (residents per district) on polygons | never the fill color: large areas look important. Use a density or share field; without one, a circle per polygon sized by the count (options.md), and say why |
| values around a midpoint (a change, a difference, a balance) | a diverging palette: a ramp with a `domain`, or `manual` classes, symmetric around the midpoint |
| a year stored as a number | classes like any number, with `"format": {"thousands_separator": false}` |
| a date field | no classes, no ramp (`field_type_mismatch`): offer the time slider (`/time`: `field`, `step` `year`, `month` or `day`) |
| a yes/no field | `categories` with the values `"true"` and `"false"` as text: one strong color, one grey |
| a field empty for more than half the features | not one to style by: say so, offer another |
| a look for some features only, by several fields or empty values | a rule: an item of `/rules` with `when` and the parts it changes |
| many points as a surface, or counted per cell | `render` (looks-and-analyses.md) |

`blend` mixes polygons, lines, flat hexagons and images; everything else
draws normally (`blend_not_drawn`).

A ramp for a long tail; the most frequent categories with the rest in grey. A
diverging ramp around 0 has a symmetric `domain`: values from -12 to 9 get
`[-12, 12]`.

<!-- layer: polygon -->
```json
{"layer_project_id": 12, "operations": [{"op": "set", "path": "/symbol/fill/color", "value": {"field": "density", "palette": "colorbrewer:YlGnBu", "scale": "log"}}]}
```

<!-- layer: point -->
```json
{"layer_project_id": 13, "operations": [{"op": "set", "path": "/classify", "value": [{"field": "category", "method": "categories", "count": 5, "palette": "colorbrewer:Dark2", "other": {"name": "Other", "marker": {"color": "#9aa3ad"}}}]}]}
```

## Palettes

- **Kind by meaning.** Sequential for low to high, diverging for two
  directions around a midpoint, qualitative for categories without an order
  (A to F is an order). Another kind warns (`palette_kind_mismatch`).
- **Sequential:** `colorbrewer:Blues` (the house default), `YlOrRd`, `YlGnBu`,
  `Greens`, `Purples`, `d3:cividis` (colour blind safe), `d3:viridis`.
  **Diverging:** `colorbrewer:PuOr`, `BrBG`, `RdBu`, `PiYG`; red to green
  (`RdYlGn`) when the user asks: house-style.md says how. **Qualitative:**
  `colorbrewer:Dark2` (points and lines, at most 5 categories), `Set2` (soft,
  for areas), `carto:Bold` (dark basemaps and imagery), `Paired` (up to 12).
  Not `colorbrewer:Set1` (pure red and green).
- Only the five `d3:` ramps are rated colorblind safe.
- **One family per map**: the focus layer takes one hue and its lightness
  carries the magnitude; context layers are grey or an outline.
- Write `"auto"` on the symbol where the user names none, on any basemap: an
  `outline` or `casing` (a darker shade of what it follows), a label's
  `color` and `halo` (readable on the basemap), an `icon_color` and a
  cluster's number (on the marker). "A darker shade of its own (or each
  class's) color" is `"auto"`; never darker colors per class by hand.
- More in house-style.md (Palette rules): which end is high, colors against
  the basemap, colors the user names.
- Grey (`#9aa3ad`) is for "Other" and features without a value, never for a
  class.

## Classes

- **How many.** 5 by default, 3 or 4 for fewer than 30 features, never more
  than 7 (`too_many_classes`). An odd number for a diverging palette, so the
  middle class holds the midpoint. At most 12 categories
  (`too_many_categories`).
- **Which method.**

| Method | When |
|---|---|
| `quantile` | the default: the same number of features in every class, so it fits skewed data |
| `natural_breaks` | when quantile splits values that belong together, or many features share one value |
| `equal_interval` | only for evenly spread values (no long tail), or a fixed scale such as 0 to 100 percent |
| `std_dev` | distance from the mean, with a diverging palette; the midpoint is the mean, not 0 |
| `heads_and_tails` | a very long tail whose few largest values should stand out; can give fewer classes than `count` |
| `geometric_interval` | values above 0 that span several orders of magnitude |
| `manual` | round limits, limits the user names, or classes symmetric around a midpoint |

- **Write the method and the count, never the classes**, for every method but
  `manual`: the server computes `from` and `to` and takes the colors from
  `palette`. `categories` need `count` (the most frequent values) or `classes`
  with `values`: without both nothing is classified.
- **Round limits.** Add `"round": true` to a computed classification: the
  server rounds its limits (1,957.385 reads 2,000). For limits of your own
  write `manual` classes: take the breaks from project_field_statistics (its
  `breaks` are break points: 4 make 5 classes), round them, and write the
  classes: the first without `from`, the last without `to`, each `from` equal
  to the `to` before it. A manual class takes no color from `palette`: write a
  color on every class (style_catalog with `classes` 4 answers a palette's
  colors for 4 classes) and keep `palette` to say where they come from.
- Computed classes cover the features the layer's saved filter keeps and are
  stored with the filter's mark: a computed method on a filtered layer needs no
  `as_drawn` breaks. Interactive and dashboard filters never change a style,
  and manual classes are never recomputed.
- A new `count` rebuilds the classes: colors and names set by hand on them are
  lost. A new `method` or `palette` keeps them.
- `fit` on a tool's classes is the tool's: never set it. A new `count`,
  `method` or `field` removes it; a change to one class keeps the classes as
  they are, `manual`.
- **Never color the classes of a computed method one by one**: set `palette`
  (with `reverse`), `count` or `method`. A class's own color only when the
  user names that class.
- **Coloring by a number**: project_field_statistics once, then one
  style_update with `"round": true`, a `unit` and a `title`.

<!-- layer: polygon -->
```json
{"layer_project_id": 12, "operations": [{"op": "set", "path": "/classify", "value": [{"field": "density", "method": "quantile", "count": 5, "round": true, "palette": "colorbrewer:YlOrRd", "unit": "per km²", "title": "Residents per km²"}]}]}
```

## Reading the legend numbers

style_update and style_get answer `legend`: per classification `features` (the
features the layer's filter keeps), `without_value`, `other` (features with a
value in no class) and per class its `count` and its `share` of `features`,
from 0 to 1. A ramp, a `render` mode and a raster have no legend numbers, and
`legend_note` says when they could not be read: go on without them. Check them
after every change of a classification:

- **A class with a `share` above 0.6** (more than 60 percent of the features),
  **or two or more classes with `count` 0**: the method does not fit the data.
  Change it to `quantile`; from `quantile` (many features share one value) to
  `natural_breaks`, or to fewer classes; a filtered layer: manual classes from
  its numbers as drawn. `equal_interval` with the shares 0.9, 0.09, 0.01, 0
  and 0:

<!-- layer: polygon, classified -->
```json
{"layer_project_id": 12, "operations": [{"op": "set", "path": "/classify/density/method", "value": "quantile"}]}
```

- **`other` above a third of `features`**: too few categories. Raise `count`,
  to 12 at most; still above a third: a coarser field, or keep the classes and
  say what share "Other" holds.
- **`without_value` above half of `features`**: the wrong field for this look
  (a label field too: 520 of 800 names empty means another field, or no
  labels). Below half, give the features without a value a grey `no_data` and
  say how many they are:

<!-- layer: polygon, classified -->
```json
{"layer_project_id": 12, "operations": [{"op": "set", "path": "/classify/density/no_data", "value": {"name": "No value", "fill": {"color": "#f2f2f2"}}}]}
```
- None of these: the classes are fine. Correct at most twice for one request,
  then answer with what the numbers say.

## Changing the map

map_update takes several operations in one call, applied in order. Take the ids from project_get_layers: a layer's `layer_project_id`, a group's
`id` (`groups`), a basemap's `id` (`map.basemaps`). The result lists what was
`applied` and, when an operation `failed`, why: send only what is left. Filters,
areas, groups and the view are in map.md.

| The wish | Operation |
|---|---|
| hide, show or rename a layer, draw another of its styles, put it under the basemap's labels or roads | `set_layer` |
| another order (the first item is drawn on top), into or out of a group | `move` |
| add, rename or hide a group, remove an empty one | `add_group`, `rename_group`, `set_group`, `remove_group` |
| only some features of a layer | `filter` |
| another basemap; terrain, 3D buildings, sky, fog | `set_basemap`; `set_scene` (the scene is `map.scene`) |
| go somewhere, frame a layer, 2D or 3D | `set_view` |
| a layer out of the project | `remove_layer`, after a card |

- **Hide, do not remove.** "I do not want to see the roads", "take it off the
  map", a context layer in the result's way: `set_layer` `visible` false,
  which works for every layer of the project. Remove only when the user says
  remove or delete: simply call `remove_layer`; without the user's pick the
  call changes nothing and answers `confirm` (per layer the option's `value`
  `remove_layer:<layer_project_id>` and `facts`). Ask with ask_user after at
  most two short sentences with the facts, one option with that value and one
  that keeps the layer; end your answer, and send the call again after the
  pick. A removed layer does not come back with the dock's undo button.
- **The view.** `set_view` only when the user asks to go somewhere or to see
  something, or when your change would not show otherwise (heights need 3D):
  at most once per answer, never empty, never the same view again. Never move
  the view in place of something you could not do.

<!-- call: map_update -->
```json
{"operations": [{"op": "set_layer", "layer_project_id": 12, "visible": false}, {"op": "set_basemap", "basemap_id": "dark"}, {"op": "set_view", "fit_layer_project_id": 13}]}
```

<!-- call: map_update -->
```json
{"operations": [{"op": "remove_layer", "layer_project_id": 12}]}
```

<!-- call: ask_user -->
```json
{"questions": [{"question": "Remove the layer Districts from the project?", "header": "Remove", "options": [{"label": "Remove it", "description": "With its 2 styles and its filter.", "value": "remove_layer:12"}, {"label": "Keep it", "description": "It stays; I can hide it.", "value": "keep"}]}]}
```

## What you cannot do

Say so in one sentence, with how the user can do it, and do the rest of the
request. No card for these, and no change in their place.

- Switch a filter row or an area on or off: the layer's Filter tab.
- Draw a shape for a filter's area: the Filter tab, under Area.
- Change the dataset's default style: a style here belongs to the layer in
  this project.
- Upload data, or edit features and their values.

## Mistakes the check answers with a fix

An error your change adds refuses the call; a warning is saved and comes back
in `issues`. Fix both before you answer; an issue of level info may stay. The
house style issues (`opacity_out_of_range`, `pale_lowest_class`,
`unrounded_breaks`, `saturated_context`, `many_saturated_icons`,
`result_covered`, `red_to_green`) are advice: fix them in one call, or keep the
look the user asked for.

- `field_type_mismatch`: a ramp or a numeric method on a text or date field.
  Use `categories`.
- `unknown_palette`, `unknown_icon`, `unknown_field`: an id or a name that
  does not exist (a palette without its namespace, such as "Blues"). Look it
  up; never guess a second time.
- "The server computes the classes of this classification": you wrote `from`,
  `to` or `values`. Send `method` and `count`, or make the method `manual`.
- `classify_target_conflict`: two classifications set the same property.
  Remove the earlier one, or point it at another with `retarget`.
- `zoom_not_whole`: the operation `round` fixes it. `zoom_needs_step`: a
  choice or an icon by zoom needs `"interpolate": "step"`.
- `override_not_per_feature`: a key that holds one value for the whole layer
  (a label's `placement`, a marker with `shape` `icon`) set in a second place.
  Set it on the base symbol only.
- `unknown_category`: a class for a value no feature has. Take the values from
  project_field_statistics.
- `filter_changed` (info): the layer's filter changed since the classes were
  computed. They stay; mention it once.

## House examples

Styles judged good go here, each with a line on its data and look and its
essential part. None yet: follow the rules above.
