---
description: "Open a layer's style panel, keep several named styles per layer, set the fill, outline, line, icon, label and height of points, lines and polygons, base any of them on a data field, by classes or by zoom, draw points as a heatmap, clusters or H3 hexagons."
sidebar_position: 1
toc_max_heading_level: 4
---

import Tabs from '@theme/Tabs';
import TabItem from '@theme/TabItem';

# Style

**The style panel sets how a layer looks on the map.** GOAT gives every new layer a style that fits its data: a color of its own, polygons with a light fill and a thin outline, points of 6 px, and small circles for a layer of more than 1,000 points. In the panel you change colors, widths, symbols and labels, base them on your data, keep several styles per layer and switch between them. Every change shows on the map at once and is saved automatically. Raster files and map services are described in [Raster layers](./raster.md).

## Open the style panel

<div class="step">
  <div class="step-number">1</div>
  <div class="content">In the <code>Layers</code> panel, click your layer. Its settings panel opens on the right with the tabs <code>Style</code>, <code>Filter</code> and <code>Metadata</code>, and the <code>Style</code> tab selected. A raster layer has the tabs <code>Style</code> and <code>Metadata</code>.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Click a row in one of the sections to open its editor next to the panel, and change the values there. The map follows each change.</div>
</div>

Below the header, the styles row shows the name of the active style (see [Named styles](#named-styles)), whether your changes are saved, and the buttons <code>Undo (Ctrl+Z)</code> and <code>Redo (Ctrl+Shift+Z)</code>.

:::info Saving
There is no save button. A check mark in the styles row means <code>Saved</code>; while a change is on its way it says <code>Saving…</code>. Without a connection the panel says <code>Offline, changes are kept while this page is open</code> and saves once the connection is back.
:::

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/style_tab.webp').default} alt="The Style tab of a polygon layer, with the symbol section, Rules, Layer, Legend and Popup visible" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>

## Sections per layer type {#how-the-panel-works}

Which sections the panel shows depends on the layer:

| Layer | Sections, from top to bottom |
| ----- | ---------------------------- |
| **Points** | <code>General</code> ([how points are drawn](#how-points-are-drawn)), [<code>Points</code>](#points), [<code>Rules</code>](./rules.md), [<code>Layer</code>](./layer_settings.md), [<code>Legend</code>](./legend.md), [<code>Popup</code>](./popup.md) |
| **Lines** | [<code>Lines</code>](#lines), [<code>Rules</code>](./rules.md), [<code>Layer</code>](./layer_settings.md), [<code>Legend</code>](./legend.md), [<code>Popup</code>](./popup.md) |
| **Polygons** | [<code>Polygons</code>](#polygons), [<code>Rules</code>](./rules.md), [<code>Layer</code>](./layer_settings.md), [<code>Legend</code>](./legend.md), [<code>Popup</code>](./popup.md) |
| **Raster file, map service** | See [Raster layers](./raster.md) |

The section named after the geometry (<code>Points</code>, <code>Lines</code> or <code>Polygons</code>) holds the symbol: one row per part, such as <code>Fill</code>, <code>Outline</code> or <code>Label</code>. This page describes the symbol and the drawing of points; <code>Rules</code>, <code>Layer</code>, <code>Legend</code> and <code>Popup</code> have pages of their own.

## Named styles {#named-styles}

A layer can keep up to 10 named styles, for example one by population and one by building age. The active one is drawn on the map and edited in the panel.

<div class="step">
  <div class="step-number">1</div>
  <div class="content">In the styles row, click the name of the active style. The layer's styles open next to the panel.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Click a style to make it active, or <code>New style</code> to add one. A style's menu (the three dots) has <code>Rename</code>, <code>Duplicate</code>, <code>Move up</code>, <code>Move down</code>, <code>Set as dataset default</code>, <code>Reset to the dataset's style</code> and <code>Delete</code>. <code>Delete</code> is greyed out for the last style.</div>
</div>

:::warning
<code>Delete</code> removes a style at once, without asking, and <code>Undo</code> cannot bring it back.
:::

- **The dataset's default style.** A layer's first style in a project is a copy of the dataset's default style. <code>Set as dataset default</code> makes a style the dataset's default, so other projects that add the dataset start with it. It needs the right to edit the dataset and is not offered for catalog layers.
- **Copy a style to another layer.** Click <code>Copy style</code> at the bottom of the styles list, then <code>Paste style</code> on another layer of the same geometry. The pasted style replaces that layer's active style.
- **Published maps.** Viewers of a published project can switch between a layer's styles; their choice is not saved.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/named_styles.webp').default} alt="The named styles menu at the top of the panel, open, with a few styles and the Duplicate, Rename and Delete actions" style={{ maxHeight: "auto", maxWidth: "680px", objectFit: "cover"}}/>
</div>

## How the editors work

- **Rows and editors.** A row sums up its part, such as a color swatch and a width. Click it to open the part's editor next to the panel; press `Esc` to close it.
- **Switching parts on and off.** Optional parts, such as <code>Outline</code>, <code>Arrows</code> or <code>Label</code>, have a switch in the header of their editor. Switching a part on again brings back its last settings.
- **How a value is set.** The small button to the right of a property sets it to one value for all features, or bases it on your data or the zoom. See [Style by data](#style-by-data).
- **Auto colors.** Where a color can follow the layer, such as an outline, a casing or a label, the color picker offers <code>Auto</code>: GOAT derives the color from the fill and updates it when the fill changes.
- **Back to the dataset's style.** <code>Reset to the dataset's style</code> (the circular arrow in an editor's header) puts that part back as the dataset's default style has it.
- **Zoom range of a part.** Each editor ends with <code>Visible</code>, the zooms at which the part is drawn. See [Layer settings](./layer_settings.md#visible).

## Polygons

| Row | What it does |
| --- | ------------ |
| <code>Fill</code> | Color, opacity and an optional pattern drawn over the color, such as hatching or dots. |
| <code>Outline</code> | The border. <code>Inside</code> keeps the outlines of neighboring polygons from overlapping. |
| <code>Height</code> | Raises the polygons in 3D, see [Height](#height). |
| <code>Marker</code> | An icon or circle inside each polygon, see [Markers on polygons and lines](#markers-on-polygons-and-lines). |
| <code>Label</code> | Text on each polygon, see [Labels](#labels). |

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/fill_editor.webp').default} alt="The Fill and Outline editors of a polygon layer, next to the map" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>

## Lines

| Row | What it does |
| --- | ------------ |
| <code>Line</code> | Color, width, dash and the shape of ends and corners. <code>Offset</code> shifts the drawn line sideways, so both directions of a road show; clicking and snapping still use the line itself. |
| <code>Casing</code> | A border along both sides of the line, as roads have on many maps. |
| <code>Arrows</code> | Symbols repeated along the line, see [Arrows](#arrows). |
| <code>Marker</code> | An icon or circle in the middle of each line, see [Markers on polygons and lines](#markers-on-polygons-and-lines). |
| <code>Label</code> | Text along or on each line, see [Labels](#labels). |

### Arrows

<code>Icon</code> picks the symbol: GOAT's arrow or any icon, such as a railway symbol. <code>Turn with the line</code> on makes the symbol point along the line; off keeps it upright, as a tree or a bus symbol should. <code>Placement</code> repeats it along the line or puts it at the middle, start or end.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/line_arrows.webp').default} alt="A line layer with arrows along the lines, and the arrow settings" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>

### Markers on polygons and lines {#markers-on-polygons-and-lines}

Turn on <code>Marker</code> with the switch in its editor to put one marker on each polygon, where its label goes, and on each line, in its middle: for example a school icon on school grounds, or a circle sized by population on each district. It has the settings of a point's marker (see [Icons and marker shapes](#icons-and-marker-shapes)), and its size and color can follow a field. To show it on some features only, [style their class](#style-one-class) and turn <code>Marker</code> on there.

## Points

| Row | What it does |
| --- | ------------ |
| <code>Size</code> | The size of the marker, set right in the section. |
| <code>Fill</code> | Color and opacity of the marker. Off draws hollow markers, with only their outline and icon. |
| <code>Outline</code> | The border of the marker. |
| <code>Icon</code> | A symbol on the marker and the marker's shape, see [Icons and marker shapes](#icons-and-marker-shapes). Off draws plain circles. |
| <code>Label</code> | Text next to each point, see [Labels](#labels). |

### Icons and marker shapes {#icons-and-marker-shapes}

<div class="step">
  <div class="step-number">1</div>
  <div class="content">In the <code>Points</code> section, click <code>Icon</code>, then the <code>Icon</code> row. The icon picker opens with the tabs <code>Symbols</code>, <code>Emoji</code> and <code>Custom</code>.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Click an icon. Under <code>Shape</code>, choose the marker it sits on, such as a circle or a pin, or <code>Icon alone</code> for no marker.</div>
</div>

To use your own icon, drop an image on the <code>Custom</code> tab (SVG, PNG, JPEG, WebP, BMP or ICO, square, with a transparent background, up to 4 MB). Uploaded icons and emoji keep their own colors.

:::tip
To give each category its own icon, set the icon [by classes](#style-by-data) of a field.
:::

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/icon_picker.webp').default} alt="The icon picker of a point layer, with a marker shape and an icon chosen" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>

### How points are drawn {#how-points-are-drawn}

In the <code>General</code> section of a point layer, <code>Draw as</code> sets how the points show:

| Option | What it draws |
| ------ | ------------- |
| <code>Points</code> | Each feature as its own symbol (the default). |
| <code>Heatmap</code> | The density of the points as a color surface. |
| <code>Clusters</code> | Nearby points merge into one symbol with their count. |
| <code>H3 hexagons</code> | The points counted or summed per hexagon. |

The heatmap, clusters and hexagons each add a section with their settings. The heatmap's and the hexagons' <code>Points</code> row sets from which zoom on the single points show instead, and the clusters' <code>Until</code> sets up to which zoom points merge; while they never show, the <code>Points</code>, <code>Rules</code> and <code>Popup</code> sections are hidden.

#### Heatmap

<code>Weight</code> counts each point once or weights it by a number field. <code>Radius</code> and <code>Intensity</code> set how far each point spreads and how strong the surface gets.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/heatmap.webp').default} alt="The same point layer drawn as a heatmap" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>

#### Clusters

<code>Value</code> is the number of points or the sum, mean, minimum or maximum of a number field: it is the number shown and what the circles grow with. <code>Merge distance</code> sets how close points must be to merge, and <code>Until</code> the zoom up to which they do. With <code>Look</code> at <code>Like the points</code>, each cluster shows the points' own marker, taken from the category most of its points have. Clusters work for layers with up to 100,000 features; for larger layers, use a heatmap or H3 hexagons.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/clusters.webp').default} alt="The same point layer drawn as clusters with counts" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>

#### H3 hexagons

<code>Value</code> is the number of points or the sum or mean of a number field, colored with a palette, continuous or in classes. <code>Size</code> at <code>Automatic</code> makes the hexagons smaller as you zoom in. <code>Height</code> raises them as columns, see [Height](#height).

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/h3.webp').default} alt="The same point layer drawn as H3 hexagons, flat and with a height" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>
<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/h3_3d.webp').default} alt="The same point layer drawn as H3 hexagons, flat and with a height" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>

## Labels {#labels}

Points, lines and polygons each have a <code>Label</code> row: text on each feature, from a field or a text of your own.

<div class="step">
  <div class="step-number">1</div>
  <div class="content">Click <code>Label</code> and turn it on with the switch in the editor's header.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Click <code>Text</code> and choose a field, or <code>Custom text</code> at the top of the list (see below).</div>
</div>

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Set <code>Size</code> and <code>Color</code>. <code>Auto</code> picks the text and halo colors so the label stays readable on the basemap.</div>
</div>

| Row | What it does |
| --- | ------------ |
| <code>Halo</code> | An outline around the letters that keeps them readable on busy backgrounds. |
| <code>Text style</code> | Font, case, letter spacing, line height, and the width at which long labels wrap. |
| <code>Numbers</code> | For a number field: decimals, thousands separator, abbreviations such as 12.3k, and a prefix or suffix such as € or km². |
| <code>Position</code> | Where the labels sit, see [Label position](#label-position). |

**Text of your own.** Under <code>Template</code>, put fields in braces, for example <code>{"{name}"}, {"{population}"} inhabitants</code>. The map shows the new text once you leave the box or press <code>Ctrl</code> + <code>Enter</code> (<code>Cmd</code> + <code>Enter</code> on a Mac); <code>Enter</code> alone starts a new line in the label, and <code>Line styles</code> sets the size, color and font of each line.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/label_editor.webp').default} alt="The Label editor with a field chosen, a halo, and the labels on the map" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>

### Label position {#label-position}

- <code>Placement</code>: <code>Automatic</code> picks a free side for each label. A fixed side, such as <code>Above</code>, keeps every label there and drops a label that would collide. Lines also offer <code>Along the line</code>, and start with it; polygons with a [height](#height) put their labels on the roofs.
- <code>Overlap</code>: off drops labels that would collide, which keeps the map clean; on draws every label.
- <code>Priority</code>: which labels are kept first when they collide, for example the cities with the most inhabitants.

:::tip
A label can differ per class, for example larger for main roads: [style the class](#style-one-class) and give it its own label. Its size and color can also change [by zoom](?mode=by-zoom#style-by-data).
:::

## Height (3D) {#height}

Polygons and H3 hexagons can stand as volumes in the map's [3D view](../map_interface.md#3d-view).

In the <code>Polygons</code> section, click <code>Height</code> and turn it on. <code>Top</code> sets how tall each polygon stands: one height for all, by zoom, by classes, in proportion to a number field (<code>By attribute</code>), or the heights a field holds (<code>Field values</code>). Fields named like `height`, `building_levels` or `floors` are suggested first; for a field that counts levels, set <code>Unit</code> to <code>Storeys × 3 m</code>. <code>Bottom</code> lifts the volume off the ground, for example for a bridge.

For H3 hexagons, <code>Height</code> in their section makes the hexagons columns as tall as their value.

- A raised layer draws no fill pattern; its outline stays on the ground and its labels sit on the roofs.
- Setting a height while the map is in 2D switches it to 3D.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/height_3d.webp').default} alt="Polygons extruded by a height field in 3D, with the Height editor open" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>

## Style by data {#style-by-data}

Almost every color, size, width and icon can follow a field, change with the zoom, or take one value per class of a field. The small button to the right of a property shows how its value is set; click it to choose another way:

| Option | What it does |
| ------ | ------------ |
| <code>Fixed</code> | One value for all features. |
| <code>By zoom</code> | The value changes with the zoom. See [By zoom](?mode=by-zoom#style-by-data). |
| <code>By attribute</code> | A color ramp over a number field, or a size in proportion to it. See [By attribute](?mode=by-attribute#style-by-data). |
| <code>Field values</code> | The field's value as it is, such as a text field that holds colors like `#2166ac`, or a number field for an icon's rotation. |
| <code>By classes</code> | One value per category or range of a field. See [By classes](#style-by-data). |

The menu lists only the options the property allows. To change features that match a condition on several fields, use [Rules](./rules.md).

<Tabs queryString="mode">
  <TabItem value="by-zoom" label="By zoom" className="tabItemBox">

### By zoom {#by-zoom}


Choose <code>By zoom</code> next to a property. In the chart, click to add a stop, drag it to move it, and set its <code>Value</code>. <code>Transition</code> sets whether the value changes gradually between stops or jumps at each one (<code>Steps</code>).

To combine both, set a size <code>By attribute</code> first and then <code>By zoom</code>: each stop keeps the field, with its own smallest and largest value, for example larger circles when zoomed in.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/width_by_zoom.webp').default} alt="A line width set By zoom, with the zoom stops" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>

  </TabItem>
  <TabItem value="by-attribute" label="By attribute" className="tabItemBox">

### By attribute {#by-attribute}


<div class="step">
  <div class="step-number">1</div>
  <div class="content">Click the button next to a property, for example <code>Color</code> in the <code>Fill</code> editor, and choose <code>By attribute</code>.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Under <code>Field</code>, choose a <strong>number field</strong>.</div>
</div>

<div class="step">
  <div class="step-number">3</div>
  <div class="content">For a color, choose a <code>Palette</code> (see <a href="#color-palettes">Color palettes</a>); for a size or width, the <code>Smallest</code> and <code>Largest</code> value.</div>
</div>

<div class="step">
  <div class="step-number">4</div>
  <div class="content">Under <code>Scale</code>, choose <code>Linear</code>, <code>Square root</code> (the usual choice for circles, which then grow by area) or <code>Logarithmic</code> (for values that span orders of magnitude).</div>
</div>

The range follows the data when it changes. To keep it, switch on <code>Fixed range</code> and type it; values outside it take the end values. <code>No data</code> sets the look of features without a value.

  </TabItem>
  <TabItem value="by-classes" label="By classes" default className="tabItemBox">

### By classes {#by-classes}


<Video src={require('/img/map/layer_style/classes.mp4').default} alt="switching a fill color from Fixed to By classes on a field" />


By classes splits the values of one field into classes and gives each class its own color, size, width, pattern or icon.

<div class="step">
  <div class="step-number">1</div>
  <div class="content">Click the button next to a property and choose <code>By classes</code>.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Choose a text, number or true/false field. Date fields cannot be classed.</div>
</div>

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Choose the <code>Method</code> (see <a href="#data-classification-methods">Classification methods</a>), the number of <code>Classes</code>, and a <code>Palette</code> or a <code>Range</code>. A number field starts with <code>Quantiles</code> and 5 classes, a text field with <code>Categories</code> and its 8 most frequent values (<code>Top 8</code>).</div>
</div>

For a number field, a histogram shows the class breaks: drag a break to move it, and the classes become <code>Manual breaks</code>.

#### The class list

Each class has a row with its value, its name, the number of features in it, an eye to hide it, and a pencil to [style the class](#style-one-class). Click the value to change it, and type a name to show it in the legend instead of the range, such as <code>High</code>. <code>Other</code> covers values in no class, <code>No data</code> features without a value.

With <code>Categories</code>, click a class's name to pick its values, and drag classes to reorder them; the legend follows. Classes you change by hand stay when the data changes.

GOAT computes the classes from the features the layer's [filter](../filter.md) keeps, and rounds their limits so they read round: `1,957.385` becomes `2,000`. If you change the filter later, the classes stay and the panel notes it; a filter in a dashboard or on a public map never changes them.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/class_list.webp').default} alt="The class list of a classification by quantiles, with the counts and the edit actions" style={{ maxHeight: "auto", maxWidth: "316px", objectFit: "cover"}}/>
</div>

#### Classification methods {#data-classification-methods}

| Method | How it forms the classes | Use it for |
| ------ | ------------------------ | ---------- |
| <code>Categories</code> | One class per value. | Text and true/false fields, or numbers that are codes. The only method for text and true/false fields. |
| <code>Quantiles</code> | About the same number of features in each class ([Quantile](https://www.plan4better.de/en/glossary/quantile-classification)). | Ranking features; creates uneven value ranges. |
| <code>Equal intervals</code> | Classes of the same width ([Equal Interval](https://www.plan4better.de/en/glossary/equal-interval-classification)). | Evenly spread values; with skewed data some classes may be empty. |
| <code>Natural breaks</code> | Breaks where the values jump (Jenks). | Values that form groups. |
| <code>Standard deviation</code> | Classes around the mean ([Standard Deviation](https://www.plan4better.de/en/glossary/standard-deviation-classification)). | Showing how far features lie from the average; works best with normally distributed data. |
| <code>Head/tail breaks</code> | For values where a few are very large. | Skewed data where the extremes matter. |
| <code>Geometric intervals</code> | Classes that grow wider by the same factor. Only for fields whose values all lie above 0. | Values that grow by orders of magnitude, such as population or prices. |
| <code>Manual breaks</code> | You type the lower bound of each class. | Thresholds of your own, the same across maps. |

With <code>Manual breaks</code>, the number of classes stays as it is: to change it, pick another method, set the count, and type the breaks again. When many features share one value, a method can make fewer classes than asked for; a note says why.

#### Several classifications

A layer can have several classifications, for example the fill color by land use and the outline width by area. Where two set the same property, the later one wins; change their order in the [legend](./legend.md) under <code>Order</code>.

#### Style one class {#style-one-class}

A class can get its own fill, outline, icon, label or zoom range.

<div class="step">
  <div class="step-number">1</div>
  <div class="content">In the header of the <code>Polygons</code>, <code>Lines</code> or <code>Points</code> section, click <code>All features</code> and pick a class.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Change the rows as usual: the changes apply to this class only, and a dot marks what differs from all features. <code>Reset</code> in a property's menu gives it the value of all features again.</div>
</div>

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Click <code>All features</code> to go back to the whole layer.</div>
</div>

A part switched off for the whole layer stays off in every class. To let classes turn it on, use <code>Allow per class</code> in the class's editor.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/class_open.webp').default} alt="One class open in the symbol section, with its own outline and the class's Visible scale" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>

  </TabItem>
</Tabs>

### Color palettes {#color-palettes}

Click <code>Palette</code> in an editor to open the palette picker. Its tabs show the kinds of palette that fit the setting: <code>Sequential</code> and <code>Diverging</code> always, <code>Categories</code> only for a classification with the method <code>Categories</code>. <code>All</code> lists every kind together, with the <code>Science and terrain</code> group: Viridis, Elevation, Magma, Cividis, Inferno, Plasma, Terrain, Hypsometric tints and NDVI.

| Kind | Example | Use it for |
| :--: | ------- | ---------- |
| <code>Sequential</code> | <img src={require('/img/map/layer_style/palettes_sequential.webp').default} alt="Sequential palettes" style={{ maxWidth: "296px" }}/> | **Values in an order**, such as rising or falling numbers. |
| <code>Diverging</code> | <img src={require('/img/map/layer_style/palettes_diverging.webp').default} alt="Diverging palettes" style={{ maxWidth: "296px" }}/> | **Values around a midpoint**, such as positive and negative values. |
| <code>Categories</code> | <img src={require('/img/map/layer_style/palettes_qualitative.webp').default} alt="Palettes for categories" style={{ maxWidth: "296px" }}/> | **Distinct categories** without an order. |

The line above the strips names the palette under the pointer and its kind; <code>In use</code> marks the palette chosen now. The arrows button (<code>Reverse</code>) turns the colors around. Ordered categories, such as travel times, can also take a sequential palette.

To change single colors of a palette, edit them in the list under the <code>Palette</code> row of the editor. The palette then becomes <code>My colors</code> (<code>Your own colors</code>) and shows in the picker under <code>Yours</code>.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/palette_picker.webp').default} alt="The palette picker of a classification by categories, under All" style={{ maxWidth: "316px" }}/>
</div>
