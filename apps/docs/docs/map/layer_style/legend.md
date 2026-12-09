---
description: "Show or hide a layer's legend, set its title and caption, choose what each classification shows and which classes are listed, and name classes instead of showing their values."
sidebar_position: 4
---

# Legend

**GOAT draws each layer's legend from its style**, under the layer's row in the <code>Layers</code> panel, in dashboards and in print layouts. In the <code>Legend</code> section of the style panel you choose whether it shows and what it contains.

## How to set up a layer's legend

<div class="step">
  <div class="step-number">1</div>
  <div class="content">In the <code>Layers</code> panel, click your layer and go to the <code>Legend</code> section of the <code>Style</code> tab.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Use <code>Show</code> to show or hide the legend. Under <code>Display</code>, <code>Name only</code> shows the layer's name without entries, for example for an aerial photo or a long list of categories.</div>
</div>

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Under <code>Title</code>, type a title; left empty, the legend uses the layer's name. Under <code>Contents</code>, add a <code>Caption</code>, for example the data source.</div>
</div>

## What the legend contains

The legend lists what the map draws: one swatch for a layer without classes, one entry per class for each [classification](./style.md#style-by-data), a ramp for a color [by attribute](./style.md?mode=by-attribute#style-by-data), and one entry per [rule](./rules.md). Hidden classes and rules that hide features have no entry.

In <code>Contents</code>, each classification has:

- <code>In legend</code>: off leaves it out.
- <code>Heading</code>: the title of its section, by default the field's name. On the result of a tool, GOAT writes it when the tool runs, in the language you use GOAT in.
- <code>Unit</code> and <code>Numbers</code>: a unit such as km² and the number format of the class bounds, with the formats labels and popups use: with <code>Percent</code>, a share of 0.25 reads <code>25%</code>.
- <code>Order</code>: the order of the sections, which is also the order in which the classifications apply.

For raster layers, see [Raster layers](./raster.md#legend).

## Which classes it lists

<code>Classes shown</code> in <code>Contents</code> decides which classes the legend lists:

- <code>All</code>: every class.
- <code>Kept by the filter</code> (the default): only the classes that still have features under the layer's [filter](../filter.md).
- <code>In view</code>: only the classes drawn in the current map view. In a print layout, the extent of the connected map counts.

## Names instead of values

A class is listed with its values or range, for example <code>2,800 to 3,600</code>. To show <code>Low</code> or <code>High</code> instead, type the name in the class list of the classification (see [The class list](./style.md#the-class-list)). A rule shows its <code>Name</code>.
