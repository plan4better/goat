# Options

Sizes, icons, labels, legend texts, heights and zoom ranges, then the options
of GOAT's style that a map needs less often. Every option is a key of the
style: set it with style_update by its path, and style_get or the check says
what a key takes. Layers 12 (polygons), 13 (points) and 14 (lines) are
invented, as in SKILL.md.

## Sizes

- A size by a number is a value form: `range` is the size at the lowest and at
  the highest value. Markers take `"scale": "sqrt"` and a range such as 4 to
  24; line widths a range such as 1 to 8.
- With sized markers, add `order` so small ones lie on top, and an
  `opacity` of 0.7 to 0.8 where they overlap. A polygon layer takes a `marker`
  too: one per polygon.
- Fixed sizes: points 6 to 10, a marker with an icon 16 to 20, lines 1.5 to 3;
  over imagery lines from 3 with a `casing`.
- Sizes in classes are a classification with `"target": "marker.size"` and
  `range`.

<!-- layer: polygon -->
```json
{"layer_project_id": 12, "operations": [{"op": "set", "path": "/symbol/marker", "value": {"color": "#08519c", "opacity": 0.8, "size": {"field": "population", "range": [4, 32], "scale": "sqrt"}}}, {"op": "set", "path": "/order", "value": {"field": "population", "top": "smallest"}}]}
```

<!-- layer: line -->
```json
{"layer_project_id": 14, "operations": [{"op": "set", "path": "/symbol/line/width", "value": {"field": "population", "range": [1, 8]}}, {"op": "set", "path": "/symbol/casing", "value": {"color": "auto", "width": 1.5}}]}
```

## Icons and emoji

- style_catalog with `kind` `icons` and no query lists every library icon by
  group: one call, then pick. Find emoji by `query`: one or two English words
  ("bus", "shop"), or the emoji itself when the user named one.
- An icon on a circle: `icon` on a marker with `shape` `circle`, drawn in
  `icon_color` on the marker's `color`, readable at 16 px or more. A size by
  zoom gets its icon where it reaches 16 (`icon` by zoom,
  `"interpolate": "step"`), a dot (`goat:circle-solid`) below, in classes
  too. The icon alone: `"shape": "icon"`, tinted with `color`.
- An emoji keeps its own colors: `color` and `icon_color` do not tint it. Use
  it with `"shape": "icon"`, and never to show a color by class.
- An icon per category: each class sets its `marker` `icon` and the base
  marker a neutral one, which "Other" and new values draw. At most 8 icons. Any
  part the classes set (an outline, a label) is set on the base too.

<!-- layer: point, classified -->
```json
{"layer_project_id": 13, "operations": [{"op": "set", "path": "/symbol/marker/size", "value": 18}, {"op": "set", "path": "/symbol/marker/icon", "value": "goat:marker"}, {"op": "set", "path": "/symbol/marker/icon_color", "value": "auto"}, {"op": "set", "path": "/classify/category/classes/c1/marker/icon", "value": "goat:school"}, {"op": "set", "path": "/classify/category/classes/c2/marker/icon", "value": "goat:shop"}, {"op": "set", "path": "/classify/category/classes/c3/marker/icon", "value": "goat:park"}]}
```

<!-- layer: point -->
```json
{"layer_project_id": 13, "operations": [{"op": "set", "path": "/symbol/marker", "value": {"shape": "icon", "icon": "emoji:1f6b2", "size": 22}}]}
```

## Labels

- `text` is a template: `{name}`, or `"{name}\n{population}"` for two lines.
  Never `{{ name }}` (`template_syntax`). Numbers take `format`. Label by a
  text field that names the feature.
- `placement`: points `auto` or a side such as `above`; lines `line` (along
  the line); polygons `inside`.
- A layer with many features gets its labels from a zoom on: `min_zoom` 13 for
  dense points, 11 for districts.

<!-- layer: point -->
```json
{"layer_project_id": 13, "operations": [{"op": "set", "path": "/symbol/label", "value": {"text": "{name}", "color": "auto", "halo": {"color": "auto"}, "placement": "above", "min_zoom": 13}}]}
```

## Legend texts

- The layer's legend heading is `/legend/title`; `"legend": false` hides the
  layer's legend.
- A classification's section has its own `title` (default: the field's name),
  a `unit` and a `format` for the class limits; a class's text is its `name`.
- Write them in the user's language, with the unit, and with a title that says
  what is counted ("Residents per km²", not the field's name).

<!-- layer: polygon, classified -->
```json
{"layer_project_id": 12, "operations": [{"op": "set", "path": "/legend/title", "value": "Districts"}, {"op": "set", "path": "/classify/density/title", "value": "Residents per km²"}, {"op": "set", "path": "/classify/density/classes/c1/name", "value": "Low"}]}
```

## Heights and 3D

- Polygons only: `/symbol/extrude` draws each polygon as a volume. A field of
  heights in metres is `{"height": {"field"}}`; a field of floors takes
  `"unit": "storeys"` (3 m each); any other number is charted with a `range`
  in metres (`{"field", "range": [0, 300]}`).
- The heights show only when the map is tilted: after the style, switch the
  view with map_update, `set_view` with `mode` `3d` and a `pitch`.

<!-- layer: polygon -->
```json
{"layer_project_id": 12, "operations": [{"op": "set", "path": "/symbol/extrude", "value": {"height": {"field": "floors"}, "unit": "storeys"}}]}
```

<!-- call: map_update -->
```json
{"operations": [{"op": "set_view", "mode": "3d", "pitch": 50}]}
```

## Zoom ranges

- `min_zoom` is the first zoom a thing is drawn at, `max_zoom` the first it is
  not. On the style they bound the layer (`/min_zoom`), on a part that part
  (`/symbol/label/min_zoom`), on a class or a rule its features, there in
  whole numbers (`zoom_not_whole`).
- A value that grows with the zoom is the form
  `{"zoom": [[10, 1], [16, 4]]}`: 1 at zoom 10, 4 at zoom 16.

<!-- layer: line, classified -->
```json
{"layer_project_id": 14, "operations": [{"op": "set", "path": "/symbol/line/width", "value": {"zoom": [[10, 1], [16, 4]]}}, {"op": "set", "path": "/classify/category/classes/c3/min_zoom", "value": 13}]}
```

<!-- layer: point -->
```json
{"layer_project_id": 13, "operations": [{"op": "set", "path": "/symbol/marker/size", "value": {"zoom": [[10, 8], [15, 18]]}}, {"op": "set", "path": "/symbol/marker/icon", "value": {"zoom": [[10, "goat:circle-solid"], [14, "goat:shop"]], "interpolate": "step"}}]}
```

## Options and when they help

Use one when the data or the user's wish asks for it; the house defaults stay
the starting point.

- **Patterns and hatching**: `/symbol/fill` takes `pattern` (`hatch_45`,
  `hatch_135`, `vertical`, `horizontal`, `cross`, `grid`, `dots`),
  `pattern_color`, `pattern_spacing` (10) and `pattern_width` (2). For planned
  against existing, protected areas, black and white print, and a second
  variable on one polygon layer: colour for the value, the pattern for the
  state.
- **Dashes**: `dash` on a line or an outline (`dashed`, `dotted`, `dash_dot`).
  Planned routes, the study area's boundary. Solid for what exists.
- **Arrows and offsets on lines**: `/symbol/arrows` (`placement` `repeat`,
  `center`, `start`, `end`, `both_ends`; `spacing`, `size`) shows a direction:
  one-way streets, flows. `/symbol/line/offset` (px, negative to the other
  side) draws two parallel lines where routes overlap.
- **Marker shapes and hollow markers**: `shape` is `circle`, `square`,
  `diamond`, `hexagon`, `pin`, `flag` and more. Shape is a second channel
  beside colour (stop types, colour blind readers). `"fill": false` draws a
  hollow marker: candidates against existing facilities, a diamond for
  candidates. A marker has no outline key: its ring is `/symbol/outline`.
- **Labels**: `format` for all numbers and `formats` per field (`decimals`,
  `percent` for shares, `abbreviate`, `always_show_sign`, `prefix`, `suffix`);
  years take `"thousands_separator": false`. `lines` styles each line of a
  template (name bold, value small and grey); `priority` (`field`, `top`)
  decides which label wins a collision; `transform`, `padding` and `max_width`
  calm a busy map. Label only key places or the top values, never every
  feature.
- **Legend**: `/legend/caption` is the source line, `/legend/display`
  `name_only` shows the layer name and no entries (hillshade, aerial photo, a
  long category list), `/legend/classes` is `filter` (default), `all` or
  `view`. A value form (a colour ramp or a size) takes `unit` and `format` for
  its end values and samples.
- **Clusters with values**: `/render` `{"type": "cluster", "value": {"op":
  "sum", "field": "pupils"}}` shows a sum or mean per cluster, not a count.
  `cluster_until_zoom` and `min_points` set where it stops.
- **No data**: a classification's `no_data` (`#f2f2f2` on the house style) and
  `other`, each with a `name`; a ramp's `no_data` colour. Say what they hold.
- **Rasters**: `stops` (`{"value", "color"}`) for threshold colours (heat
  levels, noise limits); a fixed `domain` and `unit` across scenarios;
  `hillshade` below an elevation or terrain map, subtle. See rasters.md.
