---
description: "Add rules to a layer's style: conditions on any fields that hide the matching features, show them at fewer zooms, or give them their own fill, outline, icon or label, applied in list order after the classifications."
sidebar_position: 2
---

# Rules

**A rule changes the features that match a condition.** Use it for what a [classification](./style.md#style-by-data) cannot say: several fields at once, a threshold next to categories, or empty values. For example, hide planned features below zoom 13, or draw roads under construction dashed.

Rules apply after the classifications, in list order: where two rules change the same property, the lower one in the list wins.

## How to add a rule

<div class="step">
  <div class="step-number">1</div>
  <div class="content">In the <code>Rules</code> section, click <code>Add a rule</code> (the plus).</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Under <code>When</code>, click <code>Add a condition</code>, choose a field and set the condition as in the <a href="../filter#filter-by-attribute">filter</a>. With several conditions, choose <code>Match all</code> or <code>Match any</code>.</div>
</div>

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Click <code>Add rule</code>, give it a <code>Name</code> and choose under <code>Then</code> what it does.</div>
</div>

<Video src={require('/img/map/layer_style/rules.mp4').default} alt="adding a rule with a condition, then giving it its own outline" />

## What a rule can do

- <code>Show</code>: off hides the matching features.
- <code>Zooms</code>: shows the matching features at fewer zooms than the layer.
- <code>In legend</code>: off leaves the rule out of the [legend](./legend.md).
- <code>Style the matching features</code>: gives them their own fill, outline, icon or label, as for [one class](./style.md#style-one-class).

## Manage rules

- Each row shows the rule's name and what it changes. Click it to edit the rule.
- The arrows beside a row move the rule up or down. Later rules win, so the order sets which rule applies.
- A condition the rows cannot show opens as CQL2 text (<code>Edit as CQL2</code>).

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layer_style/rules_three.webp').default} alt="The Rules section with three rules, showing what each changes and the move arrows" style={{ maxHeight: "auto", maxWidth: "100%", objectFit: "cover"}}/>
</div>
