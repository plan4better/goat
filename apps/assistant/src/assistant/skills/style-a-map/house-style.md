# House style

The defaults of Plan4Better's maps: calm, one focus, the basemap kept visible.
They are defaults, not limits: when the user or a convention asks for another
palette, pattern, dash, symbol or class setup, do it and keep it legible. The
values below are the map theme's (goatlib `MapTheme`, "calm"); a project's
design kit may replace them later, so use the colours of the user's kit when
they name one.

## Compose the map first

Style the layers of a map together: every read in one step (each style_get
and project_field_statistics at once), every write in the next, never one
layer per step. In that step the map_update comes first (hide the inputs,
put map images and points on top), then each style_update: writes run in
the order sent, so the checks of the style edits already see the tidied map
and no second write is needed.

Before the first edit on a map with several layers, decide:

1. **The focus layer**: the result, or what the user asked about. It gets the
   theme hue and the strongest look.
2. **Context layers**: an outline only (fill off, `#4a4a4a`, 1.25 to 2 px;
   dashed for the study area, a thin `#9aa0a6` for neighbours), or grey
   (`#9aa0a6` to `#c8c8c8`) at opacity 0.5 or lower, or hidden. A boundary is
   an outline, never a filled area. Land use as context: opacity 0.35 to 0.5.
3. **Inputs the result does not need** (census points, networks, a POI layer
   with hundreds of icons the question is not about): hide them with
   map_update `set_layer` `visible` false. Hide, do not remove. The start
   points or destinations the result is about (the supermarkets of "how far to
   the next supermarket") stay visible as small, calm markers above the result
   (Points and icons).
   **A result per area** (per district, per municipality): the areas with the
   measure are the focus layer, a choropleth of the share or density asked
   with its unit in the legend title. The detailed result it was counted from
   (catchments, heatmap, buffers) stays in the project, hidden, and is never
   cut at the area borders; say in one clause that it can be switched on.
   **A question about gaps** (who is not reached, where it is missing, where
   supply falls short): the gaps are the focus, in a warm hue that is
   strongest where most people are affected; what is served stays a light,
   neutral grey or is hidden. Never put the weight on the well-served areas.
   **A limit the question names** (10 minutes, 500 m) is a class limit
   (`manual` classes, a colour on every class): within it one light grey
   class (`#d9d9d9`), beyond it the classes of one warm palette (such as
   `colorbrewer:OrRd`), darker with distance, and what nothing reaches
   (`no_data`) the darkest of that palette, so
   the map shows the answer and not a quantile break at 7 or 13 minutes.
4. **One palette family per map**: one hue for the result, lightness carries
   the magnitude. Never a different saturated colour per layer. Every ramp is
   a palette GOAT has (a tool's own, or one style_catalog lists); no ramp of
   hex colours of your own unless the user names the colours.
5. **Visible against everything**: the result is not covered by another layer
   of the same geometry (order it above, thin the other one out), its lowest
   class does not vanish into the basemap (start the palette darker, raise the
   opacity or add a thin outline), and the basemap's streets and names show
   through (fill opacity 0.6 to 0.75). One fill per place: of area layers that
   overlap, only the top one keeps its fill; the others become an outline or
   are hidden, else the colours mix and neither legend reads.
6. **The basemap**: light grey unless the user asks for dark, or the story is
   live monitoring, a density glow or the night. Imagery only for parcels and
   site context, with strong colours.
7. **One language on the map**: every text you write (legend titles, class
   labels, a style's or a layer's new name) is in the user's language. When
   layer names on the map are in another language, offer once, in one
   sentence, to rename them in the project (`set_layer` `name`, the dataset
   keeps its name), and rename only after a yes.
8. **Frame the result** once, in the compose call: `set_view`
   `fit_layer_project_id` on the focus layer (per area: the areas), unless the
   user set the view or named a place. A result of two districts in a view of
   the whole region reads as a speck.
9. **Intermediate layers** (a workflow's step results the question does not
   need): one group in the user's language ("Zwischenergebnisse",
   "Intermediate results"), hidden and collapsed: `add_group`, `move` each
   layer into `new:<index>`, then `set_group` `visible` false and `expanded`
   false. The layer list then shows the answer first.
10. **Look at it** once, after the map of a run's result is composed, or when
   the user asks how the map looks: map_screenshot shows it as the user sees
   it. Fix what it reports while a change is still possible; else name it in
   the answer in one sentence.

A context layer as an outline, and a POI layer out of the way, in the call that
styles the result:

<!-- layer: polygon -->
```json
{"layer_project_id": 12, "operations": [{"op": "set", "path": "/symbol/fill", "value": false}, {"op": "set", "path": "/symbol/outline", "value": {"color": "#4a4a4a", "width": 1.5}}]}
```

<!-- call: map_update -->
```json
{"operations": [{"op": "set_layer", "layer_project_id": 13, "visible": false}]}
```

Read little before the first edit: project_get_layers once, then only the
focus layer's style and fields. Do not read the context layers' data. Call
`set_view` at most once, and only with a view that changes something.

## Defaults by layer role

| Role | Look |
|---|---|
| Result areas, classes | one hue, 5 classes (7 at most), light low and dark high, fill opacity 0.6 to 0.75, no outline wider than 0.5 px |
| Accessibility results | the tool's own palette, which the result already has: catchments `colorbrewer:YlGn` with the nearest darkest, buffers `colorbrewer:OrRd`; fill opacity 0.6 to 0.75, no outline |
| Quality classes (ÖV A to F) | always their standard colours, A to F in order (the check's `standard_colors` lists them), opacity 0.6 to 0.75, no outline; never greyed or merged, also when the question is about some classes |
| Residents joined to a result | the main layer when the question is about people: points 4 to 5 px in the result's colours (the ÖV standard colours by class, empty class `#4a4a4a`) with a thin dark outline (`#4a4a4a`, 0.5 px) so light classes show, above the result areas, which keep their classes and colours at fill opacity 0.3, never an outline only |
| Grids and hexagons | single hue like a choropleth, opacity 0.6 to 0.75, no outline, one cell size per map |
| Points | circles 4 to 6 px; many points small and muted (`#44546a`, 4 px, opacity 0.6); a stop or POI layer 3 to 5 px, one neutral colour or one accent |
| Lines | width carries the magnitude (1 to 5 px, 4 classes), one hue, a grey network `#bdbdbd` underneath |
| Diverging | only for a real midpoint, light grey `#f2f2f2` centre, teal to orange (PuOr, BrBG) with a symmetric domain |
| No data | `#f2f2f2`, always in the legend |

More than 5 categories: highlight 1 to 3 and grey out the rest, or `other`
in grey; never the classes of a GOAT tool with standard colours (ÖV A to F):
point at some of them in the answer or with the residents in them. A categorical rainbow is never the default.

## Points and icons

- Many points: small muted circles, or a heatmap or clusters; never hundreds of
  saturated icons.
- Icons for at most 6 categories and from zoom 15 (a dot before: `icon` by
  zoom, `"interpolate": "step"`), or clustered below it.
- Shape is a second channel: filled against hollow (`"fill": false`) for
  existing against candidates, a diamond for candidates, colour for the
  magnitude or the type. Beyond 4 colours vary the shape too.
- To highlight points (a class, some features, a layer), keep their colour and
  size and give them a ring: `/symbol/outline` 1.5 to 2 px, `#1f2328` on a
  light basemap, white on a dark one, or grey out the rest. One change, not
  size and colour together; those only when the user asks for them.
- A POI catalog layer (shops, amenities) is context: hide it, or draw small
  grey dots, unless it is what the user asked about. Never set `fit`.
- Start points and destinations of a result: small dark dots
  (`/symbol/marker` `color` `#4a4a4a`, `size` 6 to 8) above the result. When their layer
  holds more than the workflow used (all shops for the supermarkets), filter
  it on the map to what was used (map.md).

## Colour blind readers

Green to red is allowed when the user asks for it or a convention uses it. Say
once, in one sentence, that colour blind readers cannot tell these colours
apart, offer a safe variant (orange to blue, purple to green, `PuOr`,
`BrBG`) and do the work. Do not refuse and do not repeat the warning in the
same conversation (the check reports `red_to_green` once). If the user keeps
the red and green: lightness steps in order (monotonic), labelled classes, a
second channel such as shape or pattern. The ÖV classes A to F are exempt.
When the user names no palette, sequential and diverging defaults are
`colorbrewer:Blues`, `d3:cividis` where safety matters, `PuOr` or `BrBG`.

## Legends

- Round limits: `"round": true` on a computed classification (1,957.385 reads
  2,000), or `manual` classes with round limits. No limit with more than 3
  decimals.
- Classes are computed over the features the layer's saved filter keeps, and
  stored with it. The check says `filter_changed` when the filter changed
  later: the classes stay, mention it once. Interactive and dashboard filters
  never change a style. Manual classes are never recomputed. `filter_unreadable`
  (info): the saved filter cannot be read, so the classes cover the whole layer;
  tell the user the filter needs fixing.
- Unit and format: the classification's `unit` and `format`
  (`decimals`, `percent` for shares, `abbreviate`, `thousands_separator`
  false for years); a ramp or a size by a field takes `unit` and `format` too.
  The unit is written once, not on every label.
- Title: what is counted and the unit ("Residents per km²"), in the user's
  language, never a raw column name; class names in the user's language;
  `caption` for the source.
- 3 to 7 numeric classes, at most 12 categories. Skewed data (a class above
  60 percent, two empty classes): `quantile`, `natural_breaks`,
  `heads_and_tails` or a log ramp, not `equal_interval`.
- Number labels: `format.decimals` 2 for indicators, 0 for counts, `percent`
  for shares, no separator for years. Labels only for key places or top values.

## Rasters

Ask for the value range: the tools read no cell values. Classes or `stops` for
skewed rasters, one fixed `domain` and `unit` across scenarios, unit and end
labels in the legend, a subtle hillshade below. Hillshade and aerial photos
get a `name_only` legend.

## Palette rules

- **Which end is high.** High values take the end that stands out from the
  basemap: on a light basemap the dark end (ColorBrewer ramps as they are,
  `d3:` ramps with `"reverse": true`), on a dark one or imagery the light end
  (the other way round).
- **Against the basemap.** Light: no pale fills. Dark: no dark fills; a fixed
  outline light. Imagery (`imagery`): strong, saturated colors, a
  `casing` under lines, an outline around markers. Polygon fills at `opacity`
  0.6 to 0.75 show the basemap. Say when the basemap decided a choice.
- **The user names colors.** One color is a hex value, "a blue ramp"
  `colorbrewer:Blues`, colors of their own an inline palette: 2 to 12 hex
  colors in place of the id, at least one per class (`palette_too_short`).
  Look any other name up with style_catalog (`kind` `palettes`, `query` or
  `palette_kind`); never write a palette id you have not seen here or there.
