---
description: "Add layers by file upload, drawing, a saved connection to a WFS, WMS, WMTS, XYZ or COG service, OpenStreetMap or Overture Maps data, your datasets or the Catalog, then reorder, hide, group and edit them."
sidebar_position: 2
---


import Tabs from '@theme/Tabs';
import TabItem from '@theme/TabItem';


# Layers

**In the Layers section, layers can be added and organized**. Among others, the layer order can be adjusted, layers can be enabled/disabled, duplicated, renamed, downloaded, and removed.

<iframe width="100%" height="500" src="https://www.youtube.com/embed/McjAUSq2p_k?si=2hh0hU10l95Tkjqt" title="YouTube video player" frameborder="0" allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture; web-share" referrerpolicy="strict-origin-when-cross-origin" allowfullscreen></iframe>



## How to manage your Layers

The Layers Panel is your central hub for organizing and controlling all the data in your GOAT project. Here you can **add new datasets, arrange layer order for optimal visualization, group related layers together, and control visibility**.

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center' }}>
  <img src={require('/img/map/layers/add_layer.webp').default} alt="Add layers in GOAT" style={{ maxHeight: "flex", maxWidth: "flex", objectFit: "cover"}}/>
</div>

### Add Layers

You can add layers from [different sources](../data/dataset_types) to your map:

**New data**

- **Upload dataset**: a dataset from your device (GeoPackage, GeoJSON, Shapefile, KML, GML, CSV, XLSX, Parquet, and [GTFS](https://www.plan4better.de/en/glossary/gtfs) or [Overture](https://www.plan4better.de/en/glossary/overture-maps) archives)
- **Create layer**: a new empty layer you draw into
- **Connect data**: a layer from a saved [connection](../data/connections.md) to a WFS, WMS, WMTS, XYZ Tiles or COG service, features from OpenStreetMap or Overture Maps for an area, or GOAT's street network or public transport network for an area as a bundle

**Existing data**

- **My datasets**: anything already in your spaces
- **Catalog**: ready-made datasets from official providers

<div class="step">
  <div class="step-number">1</div>
  <div class="content">On the left panel, click <code>+ Add layer</code>.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Choose where the layer comes from.</div>
</div>

<Tabs>
  <TabItem value="Upload" label="Upload dataset" default className="tabItemBox">

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Drag a file onto the drop zone, or click to choose one. The supported formats are listed above it.</div>
</div>

<div class="step">
  <div class="step-number">4</div>
  <div class="content">Give the dataset a name and, if you like, a description. For a CSV or XLSX you can also open <code>Set up columns</code> to pick the worksheet and say whether the first row holds column names.</div>
</div>

<div class="step">
  <div class="step-number">5</div>
  <div class="content">Click <code>Upload</code>.</div>
</div>

<div class="content"><strong>Street networks and GTFS feeds:</strong> a GTFS or Overture archive is imported as a [bundle](../data/dataset_types#datasets-made-of-several-layers) rather than a single layer, and a public transport feed asks you to link it to a street network. See [Network Datasets](../data/builtin_datasets#bringing-your-own-networks) for where to get this data and what happens on import.</div>

  </TabItem>
  <TabItem value="Create" label="Create layer" className="tabItemBox">

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Enter a <strong>layer name</strong>, select the <strong>geometry type</strong> (<code>Point</code>, <code>Line</code>, <code>Polygon</code>, or <code>Table</code>), and define your <strong>fields</strong>. For full details, see [Layer Editing](./layer_editing).</div>
</div>

  </TabItem>
  <TabItem value="My datasets" label="My datasets" className="tabItemBox">

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Browse or search your spaces for the dataset you want.</div>
</div>

<div class="step">
  <div class="step-number">4</div>
  <div class="content">Select one or more and click <code>Add layer</code> (<code>Add 3 layers</code> when you have selected three).</div>
</div>

  </TabItem>
  <TabItem value="Catalog" label="Catalog" className="tabItemBox">

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Search and filter the [Catalog](../workspace/catalog) for the dataset you need. The same filters as the Catalog page are available here. The datasets that touch the current map view come first. When only some of them do, the list shows them under <code>In this area (n)</code> and the others under <code>Elsewhere (n)</code>.</div>
</div>

<div class="step">
  <div class="step-number">4</div>
  <div class="content">Select one or more datasets and click <code>Add layer</code>. GOAT prepares a copy for your project; the layer reads <code>Preparing data …</code> while that runs.</div>
</div>

  </TabItem>
  <TabItem value="External" label="Connect data" className="tabItemBox">

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Choose a source on the left:<ul><li>A saved connection under <code>Pinned</code> or <code>Recent</code>, <code>All connections</code> to see every one, or <code>New connection</code> to connect a service by its address.</li><li>Under <code>Provided by GOAT</code>: <code>OpenStreetMap</code> or <code>Overture Maps</code> to add their features for an area, <code>Street network</code> to cut GOAT's routing network to an area, or <code>Public transport network</code> to cut GOAT's public transport network to an area.</li></ul></div>
</div>

<Tabs>
  <TabItem value="Connections" label="Connections" default className="tabItemBox">

A [connection](../data/connections.md) keeps the address of a WMS, WMTS, WFS, XYZ Tiles or COG service and, if it needs one, its sign-in, so you and the people you share it with add its layers without entering the address again.

<div class="step">
  <div class="step-number">4</div>
  <div class="content">Open a connection. To create one, click <code>New connection</code>, paste the address under <code>Paste a link</code>, click <code>Detect</code>, choose a <code>Sign-in</code> if the service needs one, and click <code>Connect</code>. [Create a connection](../data/connections.md#create) explains each field.</div>
</div>

<div class="step">
  <div class="step-number">5</div>
  <div class="content">Tick the layers you want. The preview shows the layer you click.</div>
</div>

<div class="step">
  <div class="step-number">6</div>
  <div class="content">Click the button that names how many layers you ticked, for example <code>Add 3 layers</code>.</div>
</div>

What to expect from each kind of service:

<Tabs>
  <TabItem value="WFS" label="WFS" default className="tabItemBox">

- Added by its **GetCapabilities** link.
- Pick **one layer** at a time.
- Its features are **copied into GOAT** as a new dataset, which you can style, filter and analyse.
- When a WMS server also runs a WFS at the same address, the form lets you choose between <code>Show live (WMS)</code> and <code>Import features (WFS)</code>.

</TabItem>
  <TabItem value="WMS" label="WMS" className="tabItemBox">

- Added by its **GetCapabilities** link.
- You can pick several layers, but GOAT **draws them as one** map layer, in the order you picked them.

</TabItem>
  <TabItem value="WMTS" label="WMTS" className="tabItemBox">

- Add it by a **direct URL** or a **GetCapabilities** link.
- Pick **one layer** at a time.
- The projection must be **Web Mercator (EPSG:3857)** with the standard (GoogleMaps) zoom levels. A layer offered only in other projections or tile grids can't be shown, and the list says why.

</TabItem>
  <TabItem value="XYZ" label="XYZ" className="tabItemBox">

- Any tile URL with <code>&#123;z&#125;/&#123;x&#125;/&#123;y&#125;</code> placeholders is an **XYZ Tiles** layer.
- For a service that counts its tile rows from the south (TMS), write <code>&#123;-y&#125;</code> instead of <code>&#123;y&#125;</code>.
- <code>&#123;s&#125;</code> spreads the requests over the subdomains a, b and c; <code>&#123;switch:1,2,3&#125;</code> over the ones it names (16 at most). Layers shown through GOAT load every tile from the first of these subdomains; layers your browser loads spread their requests over all of them.
- The address is the layer, so there is no list to pick from. Check that the preview shows what you expect.

</TabItem>
  <TabItem value="COG" label="COG" className="tabItemBox">

- A **Cloud Optimized GeoTIFF (COG)** is added by a direct <code>.tif</code> or <code>.tiff</code> link.
- The file is read in pieces straight from where it is stored, so nothing is uploaded to GOAT.
- A COG has no sign-in.

</TabItem>
</Tabs>

  </TabItem>

  <TabItem value="OpenData" label="OpenStreetMap / Overture Maps" className="tabItemBox">

GOAT keeps a copy of [OpenStreetMap](https://www.openstreetmap.org) and [Overture Maps](https://overturemaps.org) and copies the features you choose into a new layer, which you can then style, filter and analyse. The layer is a snapshot: later edits at the source do not show up in it.

<div class="step">
  <div class="step-number">4</div>
  <div class="content">Choose the <code>Area</code>. It starts as the <code>Map view</code>: pan and zoom the map until the dashed box shows the area. To describe it another way, use <code>Add to area</code>:<ul><li><code>Regions</code>: pick them from a searchable list.</li><li><code>Draw polygon</code>: click its corners on the map, double-click to finish.</li><li><code>Point and radius</code>: click the centre, then set the radius under it. Its pen icon lets you drag the centre or the edge on the map.</li></ul><p>Regions, polygons and circles can be combined into one area. The map view replaces them, and they replace the map view. Remove a part with the cross on its row; <code>Cancel</code> or the Escape key stops drawing. Every feature that touches the area is added, including one that crosses its border.</p></div>
</div>

<div class="step">
  <div class="step-number">5</div>
  <div class="content">Under <code>Features</code>, pick what to add:<ul><li>OpenStreetMap: <code>Points</code>, <code>Lines</code> or <code>Polygons</code> under <code>Geometry type</code>.</li><li>Overture Maps: a <code>Theme</code>, such as <code>Places</code>, <code>Buildings</code> or <code>Divisions</code>. A layer has one geometry, so for a theme holding several, choose one under <code>Geometry type</code>.</li></ul></div>
</div>

<div class="step">
  <div class="step-number">6</div>
  <div class="content">Optionally, add only some features:<ul><li><code>Quick picks</code> (OpenStreetMap, and Overture Maps places) add common filters in one click, such as <code>Schools</code> or <code>Supermarkets</code>.</li><li>Under <code>Tag filters</code> (OpenStreetMap) or <code>Attribute filters</code> (Overture Maps), click <code>Add filter</code>. Choose a <code>Tag</code> or <code>Attribute</code>, then one or more <code>Values</code>. Leave the values empty to keep every feature that has the tag. The lists show what is found in the area, with the number of features where it has been counted.</li><li>With several filters, choose whether to keep features matching <code>all</code> or <code>any</code> of them.</li><li>The info button next to a filter opens what the tag means in the OpenStreetMap wiki, or the Overture Maps documentation.</li><li>For a condition the filters cannot express, switch from <code>Filters</code> to <code>SQL</code> and write one, for example <code>tags['amenity'] IN ('school', 'kindergarten')</code>.</li></ul></div>
</div>

<div class="step">
  <div class="step-number">7</div>
  <div class="content">Under <code>Result</code>, check the <code>Layer name</code> and where to <code>Save to</code>, then click <code>Add layer</code>. The layer appears when the job is done.</div>
</div>

:::info

A layer holds up to 1,000,000 features. When the area holds more, or is too large to read, GOAT asks you to <code>Choose values for a filter, or a smaller area</code>. Values can make even a whole country fit, such as <code>shop</code> = <code>supermarket</code> for all supermarkets in Germany, or <code>category</code> = `grocery_store` in Overture Maps. <code>Add layer</code> waits while GOAT checks the size of the area.

:::

The licence of the data is shown at the top of the pane: OpenStreetMap is published under the ODbL, Overture Maps under the ODbL, with places under CDLA-Permissive 2.0. Credit the source when you share maps made with it.

  </TabItem>
  <TabItem value="StreetNetwork" label="Street network" className="tabItemBox">

<code>Street network</code> cuts the network GOAT routes on to an area and saves it as a street network [bundle](../data/dataset_types#datasets-made-of-several-layers) with its edges and nodes. Every street touching the area is kept whole, with its slope, so routing tools pick the bundle like any other street network and route uphill and downhill as on GOAT's own network.

<div class="step">
  <div class="step-number">4</div>
  <div class="content">Choose the <code>Area</code>, as for OpenStreetMap. It can be up to about 1,000 km²; for a larger one the pane says it is too large.</div>
</div>

<div class="step">
  <div class="step-number">5</div>
  <div class="content">Give the bundle a name under <code>Bundle name</code> and click <code>Add layer</code>.</div>
</div>

<p></p>

The bundle is added as soon as its edges and nodes are in. Its routing graph is built next, and routing tools use it once its status reads <code>Build succeeded</code>.

  </TabItem>
  <TabItem value="PublicTransportNetwork" label="Public transport network" className="tabItemBox">

<code>Public transport network</code> cuts GOAT's public transport network to an area and saves it as a [GTFS](https://www.plan4better.de/en/glossary/gtfs) public transport network [bundle](../data/dataset_types#datasets-made-of-several-layers). What the bundle keeps:

- **Every line that serves a stop in the area, whole**: all its trips and every stop they call at, also outside the area, so a trip still runs from its first stop to its last.
- **Stops with their station**: a platform just outside the area is included when its station is inside it.

<div class="step">
  <div class="step-number">4</div>
  <div class="content">Choose the <code>Area</code>, as for OpenStreetMap. The map greys out where the public transport network has no data, since an area there holds no lines.</div>
</div>

<div class="step">
  <div class="step-number">5</div>
  <div class="content">Under <code>Modes</code>, choose the modes whose lines are kept. <code>Exclude long-distance lines</code>, on by default, removes a line with all its trips if, on a typical trip, its stops are more than 20 km apart on average, or it covers more than 150 km and stops less often than every 12 km (distances in a straight line). This usually takes out high-speed and InterCity trains, night trains, long-distance coaches and long ferry routes, while regional trains and coaches that stop often in town stay.</div>
</div>

<div class="step">
  <div class="step-number">6</div>
  <div class="content">Give the bundle a name under <code>Bundle name</code> and click <code>Add layer</code>.</div>
</div>

<p></p>

The bundle is added as soon as its layers are in. Then:

- Its timetable and its links to GOAT's default street network are built, which takes a few minutes. Its status reads <code>Building</code> until then.
- Once it reads <code>Build succeeded</code>, the bundle works for public transport catchments and heatmaps like an uploaded feed.
- If the build fails, the status reads <code>Build failed</code>, and <code>Rebuild bundle</code> builds it again.

:::info Size of the area

The area can be up to 2,000 km², which fits a city such as Greater London; for a larger one the pane says it is too large.

:::

  </TabItem>
</Tabs>

  </TabItem>
</Tabs>

:::tip tip

You can manage all your datasets on the [Content page](../workspace/content). 

:::

### Order Layers

When visualizing several data sets at once, the layer order is crucial for creating clear, readable maps. Therefore, **the layer order can be changed interactively**.

<strong> Click on the layer</strong> you want to move, then <strong>drag and drop</strong> the layer to your desired position.

### Show / Hide Layers

Click the <img src={require('/img/icons/eye.png').default} alt="Add layers in GOAT" style={{ maxHeight: "20px", maxWidth: "20px", objectFit: "cover"}}/> icon next to the layer name to  <strong>temporarily hide</strong> a layer from the map view. Clicking the eye again will <strong>make the layer visible</strong> again.

### Group Layers

Click the <img src={require('/img/icons/layer.png').default} alt="Group layers" style={{ maxHeight: "20px", maxWidth: "20px", objectFit: "cover"}}/> <code>Create Group</code> button on top of the Layers Panel to **create layer groups** that help organize related datasets together. 

<div class="step">
  <div class="step-number">1</div>
  <div class="content">Click the <code>Create Group</code> button <img src={require('/img/icons/layer.png').default} alt="Group layers" style={{ maxHeight: "20px", maxWidth: "20px", objectFit: "cover"}}/> at the top of the Layers Panel.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Enter a <strong>name for your layer group</strong> in the dialog that appears.</div>
</div>

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Click <code>Create</code> to <strong>create the new layer group</strong>.</div>
</div>

<div class="step">
  <div class="step-number">4</div>
  <div class="content"><strong>Drag and drop layers</strong> from the main layers list into your newly created group to organize them.</div>
</div>

<div class="step">
  <div class="step-number">5</div>
  <div class="content">Use the <strong>expand/collapse arrow</strong> next to the group name to show or hide the group contents.</div>
</div>

### Layer Options

By clicking on <img src={require('/img/icons/3dots.png').default} alt="Options" style={{ maxHeight: "20px", maxWidth: "20px", objectFit: "cover"}}/> <code>More options</code> icon next to each layer you have further options to <strong>manage and organize</strong> the selected layer.

<div style={{ display: 'flex', justifyContent: 'center' }}>
<img src={require('/img/map/layers/layer_options.webp').default} alt="Layer Options" style={{ maxHeight: "auto", maxWidth: "420px", objectFit: "cover", alignItems: 'center'}}/>
</div>

<p></p>

:::tip tip

Want to change the design of your layers? See [Layer Style](../map/layer_style/style.md).  
Only want to visualize parts of your dataset? See [Filter](./filter). 

:::

### Bundles

A [bundle](../data/dataset_types#datasets-made-of-several-layers) shows in a project as a group holding its layers. Its <code>More options</code> menu offers <code>Zoom to</code>, which shows all of its layers, <code>Rename</code> and <code>Remove bundle</code>; a public transport network also offers <code>Explorer</code> and <code>Download</code>.

A street network or public transport network builds the data GOAT routes on from its layers, after an import and after an edit. While that runs, a spinner shows on the bundle's row; if it fails, a warning names the parts that could not be built, for example <code>Build failed: Stop connections</code>. Click either, or the row, to open the bundle's settings. Under <code>Metadata</code>, each part's status reads <code>Building</code>, <code>Build succeeded</code>, <code>Build failed</code> or <code>Build outdated</code>, and <code>Rebuild bundle</code> builds it again. A build that has not finished after an hour counts as failed. Routing tools use a bundle once its status reads <code>Build succeeded</code>.

<code>Download</code> saves a public transport network as a GTFS feed: a `.zip` with the feed's files as the bundle is saved now, which can be uploaded again. It is prepared in the background, like any [dataset download](../workspace/content.md#downloading-a-dataset).

A bundle deleted from your content leaves every project it is in, and comes back to them if you restore it from the Trash.

### Edit Features

Use <code>Edit features</code> from the layer's <code>More options</code> menu to update feature data directly on the map.

<div class="step">
  <div class="step-number">1</div>
  <div class="content">Click <code>Edit features</code> in the layer options to <strong>start editing mode</strong>.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Click a feature on the map to <strong>open its attributes</strong> in the right-side panel.</div>
</div>

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Update the values you want to change in the <code>Feature attributes</code> panel.</div>
</div>

<div class="step">
  <div class="step-number">4</div>
  <div class="content">Click <code>Done</code> to confirm the feature edit.</div>
</div>

<div class="step">
  <div class="step-number">5</div>
  <div class="content">Click <code>Save</code> to apply all pending changes, or <code>Discard</code> to cancel them.</div>
</div>
