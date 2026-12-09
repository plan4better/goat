---
description: "Style raster files and map services: draw a raster as an image, a color range, categories or a hillshade, compute band indices such as NDVI, pick a WMS style, and set resampling, adjustments, no data, the legend and the popup."
sidebar_position: 6
---

# Raster layers

**Raster files and map services have a style panel of their own.** Instead of fill and outline, a raster file is drawn from its cell values: as an image, a color range, categories or a hillshade. A map service (WMS, WMTS or XYZ) sends finished pictures in its own style.

| Layer | Sections, from top to bottom |
| ----- | ---------------------------- |
| **Raster file** | <code>General</code>, a section for its colors, <code>Layer</code>, <code>Legend</code>, <code>Popup</code> |
| **Map service** | <code>General</code> (only for a WMS service with several styles), <code>Layer</code>, <code>Legend</code> |

To open it, click your layer in the <code>Layers</code> panel. Rasters have no [rules](./rules.md).

## How a raster is drawn {#draw-as}

In <code>General</code>, <code>Draw as</code> sets how the cells are drawn:

| Option | What it draws |
| ------ | ------------- |
| <code>Image</code> | The cells as stored: the bands (<code>True color</code>, <code>False color</code> or <code>Custom</code>), or the file's own color table. |
| <code>Color range</code> | A palette over the cell values, continuous or in classes, for example for elevation. |
| <code>Categories</code> | One color per cell value, for example for land cover. |
| <code>Hillshade</code> | Shaded relief from elevation, with or without colors. |

For the options other than <code>Image</code>, <code>Band</code> chooses the band to draw. For a color range or a hillshade it also offers the indices <code>NDVI</code> (vegetation), <code>NDMI</code> (moisture) and <code>NDWI</code> (water), and <code>Formula</code> for your own calculation from the bands, such as <code>(b1 - b2) / (b1 + b2)</code>.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/raster_draw_as.webp').default} alt="A raster layer with the Draw as menu open" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>

- **Color range.** <code>From the data</code> sets the range to the band's 2nd to 98th percentile. Drag the ends or class breaks on the histogram to adjust them. <code>Outside</code> draws cells beyond the range in the end colors or leaves them out. The palettes are those of [vector layers](./style.md#color-palettes).
- **Categories.** Each value gets its own class; a file with a color table keeps its colors. Rename, recolor, hide or reorder the classes; the legend follows.
- **Hillshade.** Set where the light comes from, how high it stands and the <code>Strength</code> of the shading, and optionally colors under it.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/raster_color_range.webp').default} alt="An elevation raster drawn with a color range, and its color range editor" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>

## Map services {#map-services}

A map service sends finished pictures, drawn in the service's own style. If a WMS service offers several styles, pick one under <code>Service style</code> in <code>General</code>. Its legend shows the service's own legend image when it has one.

## Layer settings {#layer-settings}

The <code>Layer</code> section has <code>Opacity</code>, <code>Blend</code>, <code>Visible</code> and <code>Position</code> as for [vector layers](./layer_settings.md). <code>Blend</code> is greyed out while a color range, categories or a hillshade draws the colors. The section also has:

- <code>Resampling</code>: <code>Smooth</code> or <code>Nearest</code>. Categories always stay sharp.
- <code>Adjustments</code> (only with <code>Draw as</code> set to <code>Image</code>): <code>Brightness</code>, <code>Contrast</code>, <code>Saturation</code> and <code>Hue</code>. Switching to another <code>Draw as</code> clears them.
- <code>No data</code> (raster files): cell values drawn transparent. Pick one on the map or type it; empty uses the file's own no-data value.

A newly added raster drawn with a color range, categories or a hillshade starts <code>Below the basemap's labels</code>, so place names stay readable on top.

## Legend {#legend}

The legend shows the raster's color range, classes or categories. In the [legend](./legend.md)'s <code>Contents</code>, <code>Unit</code> adds a unit such as m or dB(A), shared with the popup, and for a color range <code>Lowest label</code> and <code>Highest label</code> replace its end values.

## Popup {#popup}

A raster file's popup shows the value of the cell under the pointer, with its unit and, where it has one, the name of its class or category. For a file with several bands, <code>Values</code> chooses the band the style uses or all bands. In blocks and HTML (see [Popup](./popup.md)), use the fields <code>value</code>, <code>class</code> and <code>band_1</code>, <code>band_2</code> and so on.

A raster drawn as a color range, categories or a hillshade opens its popup on click by default; an image has none until you turn it on. Some rasters can only open it on click, and then <code>Show on</code> offers no hover.
