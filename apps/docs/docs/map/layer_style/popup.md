---
description: "Show a feature's details in a popup on click or hover, built from blocks or your own HTML, and set its layout."
sidebar_position: 5
---

# Popup

**A popup shows a feature's details when someone clicks or hovers it.** You build it from blocks or HTML in the <code>Popup</code> section of the style panel.

## How to set up a popup

<div class="step">
  <div class="step-number">1</div>
  <div class="content">In the <code>Layers</code> panel, click your layer and go to the <code>Popup</code> section of the <code>Style</code> tab.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Under <code>Show on</code>, choose when it opens: <code>On click</code>, <code>Only on hover</code>, <code>On click and on hover</code>, or <code>Off</code>.</div>
</div>

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Click <code>Content</code>, then <code>Add block</code>, and choose the blocks to show (see below). The arrows beside a block move it.</div>
</div>

<div class="step">
  <div class="step-number">4</div>
  <div class="content">Click <code>Appearance</code> to set the <code>Layout</code> (next to the feature, or <code>Pinned</code> in a corner of the map), the size and the header. Switch on <code>Preview</code> to see the popup of a sample feature while you edit.</div>
</div>

| Block | What it shows |
| ----- | ------------- |
| <code>Field list</code> | The fields you choose, as a table or a list. <code>Show first</code> keeps long lists short; the rest opens with "See more". |
| <code>Text</code> | Formatted text, with field values inserted. |
| <code>Image</code> | An image from a field of image addresses or from one address. |
| <code>Button</code> | A link, built from the feature's values with <code>{"{{field_name}}"}</code>. |
| <code>Badge</code> | A field's value as a colored badge. |
| <code>Divider</code> | A line between blocks. |

## HTML mode

For a design of your own, set <code>Mode</code> in the <code>Content</code> editor to <code>HTML</code>; GOAT converts your blocks into HTML the first time. Click the <code>HTML</code> row to write your markup next to a live preview, and insert field values with <code>{"{{field_name}}"}</code> (type <code>{"{{"}</code> for suggestions). Click <code>Save</code> to apply it.

For raster layers, see [Raster layers](./raster.md#popup).
