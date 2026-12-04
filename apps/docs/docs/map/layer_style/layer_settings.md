---
description: "Set what applies to a whole layer in the Layer section of its style: opacity, blend mode, the zooms it shows at (0 to 24, also per part, class and rule), draw order, position among the basemap's layers and a time slider."
sidebar_position: 3
---

# Layer settings

**The <code>Layer</code> section of the style panel holds what applies to the whole layer**: <code>Opacity</code>, <code>Blend</code>, <code>Visible</code>, <code>Draw order</code>, <code>Position</code> and <code>Time</code>. For raster layers, see [Raster layers](./raster.md#layer-settings).

To open it, click your layer in the <code>Layers</code> panel; the <code>Layer</code> section is in the <code>Style</code> tab, under the symbol and <code>Rules</code>.

:::note[Screenshot placeholder]
Screenshot: The <code>Layer</code> section of a polygon layer.
:::

## Opacity

The opacity of the whole layer.

## Blend {#blend}

<code>Blend</code> sets how the layer's colors mix with the basemap and the layers below it.

| Mode | What it does |
| ---- | ------------ |
| <code>Normal</code> | Covers what is below (the default). |
| <code>Multiply</code> | Darkens, so the streets and names below stay visible. White in the layer disappears. |
| <code>Screen</code> | Lightens; meant for dark basemaps. |
| <code>Luminosity</code> | Keeps the colors below and takes the layer's brightness, for example to lay a relief image over colored areas. |
| <code>Plus lighter</code> | Adds light, so the layer glows on a dark basemap. |

The menu describes the other modes in a line each. Points drawn as points, a heatmap or clusters have no <code>Blend</code> row, and heights always draw without blending.

:::note[Screenshot placeholder]
Screenshot: The same layer over an aerial basemap in <code>Normal</code> and in <code>Multiply</code>, side by side.
:::

## Visible {#visible}

<code>Visible</code> sets the zooms at which the layer is drawn, from **0 (world view) to 24 (street level)**. A new layer is visible at all zooms.

Click <code>Visible</code> and drag the two handles of the scale. A handle at the end of the scale means no limit on that side. The triangle under the scale marks the map's current zoom; click under the scale to zoom the map there.

Parts of the symbol (such as the label), [classes](./style.md#style-one-class) and [rules](./rules.md) can narrow the range further, never widen it. For example, show the labels only from zoom 13 on.

:::tip
Show detailed features such as buildings or [POIs](https://www.plan4better.de/en/glossary/point-of-interest) from zoom 14 on, regional data such as boundaries at zoom 8 to 16, and summaries such as heatmaps up to zoom 14.
:::

:::note[Screenshot placeholder]
Screenshot: The <code>Visible</code> scale with both handles set and the triangle at the current zoom.
:::

## Draw order

Which features are drawn on top: as in the data, the first class on top, or the smallest or largest values of a number field on top.

## Position {#position}

Where the layer is drawn among the basemap's layers: <code>On top</code>, <code>Below the basemap's labels</code> or <code>Below the basemap's roads</code>. The row shows on the project page only; the position belongs to the layer in this project, so it stays when you switch styles or basemaps.

## Time

<code>Time</code> adds a time slider under the layer in the <code>Layers</code> panel, stepping through a year field or a date field by year, month or day. The slider shows one step at a time and starts at the latest.

:::note[Screenshot placeholder]
Screenshot: The time slider under a layer's row in the <code>Layers</code> panel.
:::
