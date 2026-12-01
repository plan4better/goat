---
description: "Add layers by file upload, drawing, a WFS, WMS, WMTS, XYZ or COG service, OpenStreetMap or Overture Maps data, your datasets or the Catalog, then reorder, hide, group and edit them."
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
- **Fetch / Connect data**: a layer served by WFS, WMS, WMTS, XYZ Tiles or COG, added by URL, features from OpenStreetMap or Overture Maps for an area, or GOAT's street network or public transport network for an area as a bundle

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
  <div class="content">Search and filter the [Catalog](../workspace/catalog) for the dataset you need. The same filters as the Catalog page are available here.</div>
</div>

<div class="step">
  <div class="step-number">4</div>
  <div class="content">Select one or more datasets and click <code>Add layer</code>. GOAT prepares a copy for your project; the layer reads <code>Preparing data …</code> while that runs.</div>
</div>

  </TabItem>
  <TabItem value="External" label="Fetch / Connect data" className="tabItemBox">

<div class="step">
  <div class="step-number">3</div>
  <div class="content">On the left, under <code>Provided by GOAT</code>, choose <code>OpenStreetMap</code> or <code>Overture Maps</code> to add their features for an area, <code>Street Network</code> to cut GOAT's routing network to an area, or <code>Public Transport Network</code> to cut GOAT's public transport network to an area, or under <code>Connect a service</code> choose <code>OGC Services</code> to add a web service by its address.</div>
</div>

<Tabs>
  <TabItem value="OGC" label="OGC Services" default className="tabItemBox">

<div class="step">
  <div class="step-number">4</div>
  <div class="content">Enter the <code>URL</code> of the service, then follow the steps for the kind of source you are adding.</div>
</div>

<Tabs>
  <TabItem value="WFS" label="WFS" default className="tabItemBox">
    <div class="step">
      <div class="content"><p>A WFS layer needs a <strong>GetCapabilities</strong> link.</p>You then choose which layer to add. <strong>Only one layer can be added at a time.</strong></div>
    </div>
  </TabItem>

  <TabItem value="WMS" label="WMS" className="tabItemBox">
    <div class="step">
      <div class="content"><p>A WMS layer also needs a <strong>GetCapabilities</strong> link.</p>You can select several layers here, but GOAT <strong>merges them into one</strong>.</div>
    </div>
  </TabItem>

  <TabItem value="WMTS" label="WMTS" className="tabItemBox">
    <div class="step">
      <div class="content"><p>A WMTS can be added by <strong>direct URL</strong> or <strong>GetCapabilities</strong> link. If the URL carries more than one layer, only one can be added at a time.</p>The projection must be <strong>Web Mercator (EPSG:3857)</strong> and GoogleMaps compatible. Zoom levels differ otherwise, so a source that does not meet both will not appear in the list.</div>
    </div>
  </TabItem>

  <TabItem value="XYZ" label="XYZ" className="tabItemBox">
    <div class="step">
      <div class="content"><p>An <strong>XYZ Tiles</strong> layer is any tile URL with <code>&#123;z&#125;/&#123;x&#125;/&#123;y&#125;</code> placeholders. For a service that counts its tile rows from the south (TMS), write <code>&#123;-y&#125;</code> instead of <code>&#123;y&#125;</code>; <code>&#123;s&#125;</code> spreads the requests over the subdomains a, b and c, and <code>&#123;switch:1,2,3&#125;</code> over the ones it names (16 at most). The address is the layer, so there is no list to choose from; check that the preview shows what you expect.</p></div>
    </div>
  </TabItem>

  <TabItem value="COG" label="COG" className="tabItemBox">
    <div class="step">
      <div class="content"><p>A <strong>Cloud Optimized GeoTIFF (COG)</strong> is added by a direct <code>.tif</code>/<code>.tiff</code> link. The file is read in pieces straight from where it is stored, so nothing is uploaded to GOAT.</p></div>
    </div>
  </TabItem>
</Tabs>

  </TabItem>

  <TabItem value="OpenData" label="OpenStreetMap / Overture Maps" className="tabItemBox">

GOAT keeps a copy of [OpenStreetMap](https://www.openstreetmap.org) and [Overture Maps](https://overturemaps.org) and copies the features you choose into a new layer, which you can then style, filter and analyse. The layer is a snapshot: later edits at the source do not show up in it.

<div class="step">
  <div class="step-number">4</div>
  <div class="content">Pick what to add. For OpenStreetMap that is <code>Points</code>, <code>Lines</code> or <code>Polygons</code>; for Overture Maps one of its themes, such as <code>Places</code>, <code>Buildings</code> or <code>Divisions</code>. A layer has one geometry, so for a theme holding several, choose one under <code>Feature type</code>.</div>
</div>

<div class="step">
  <div class="step-number">5</div>
  <div class="content"><p>Choose the <code>Area</code>. It starts as the <code>Map view</code>: pan and zoom the map until the dashed box shows the area. Under <code>Add to area</code> you can instead pick <code>Regions</code> from a searchable list, <code>Draw polygon</code> on the map (click its corners, double-click to finish), or place a <code>Point and radius</code> (click the centre, then set the radius under it; its pen icon lets you drag the centre or the edge on the map). Regions, polygons and circles can be combined into one area; the map view replaces them, and they replace the map view. Remove a part with the cross on its row; <code>Cancel</code> or the Escape key stops drawing.</p>Every feature that touches the area is added, including one that crosses its border.</div>
</div>

<div class="step">
  <div class="step-number">6</div>
  <div class="content"><p>To add only some features, click <code>Add filter</code> under <code>Tag filters</code> (OpenStreetMap) or <code>Attribute filters</code> (Overture Maps). Choose a <code>Tag</code> or <code>Attribute</code>, then one or more <code>Values</code>; leave the values empty to keep every feature that has the tag. The lists show what is found in the area, with the number of features where it has been counted. With several filters, choose whether to keep features matching <code>all</code> or <code>any</code> of them. The info button next to a filter opens what the tag means in the OpenStreetMap wiki, or the Overture Maps documentation.</p>For a condition the builder cannot express, switch to <code>SQL</code> and write one, for example <code>tags['amenity'] IN ('school', 'kindergarten')</code>.</div>
</div>

<div class="step">
  <div class="step-number">7</div>
  <div class="content">Check the <code>Layer name</code> and where to <code>Save to</code>, then click <code>Add layer</code>. The layer appears when the job is done.</div>
</div>

:::info

A layer holds up to 1,000,000 features. When the area holds more, or is too large to read, GOAT asks you to <code>Choose values for a filter, or a smaller area</code>. Values can make even a whole country fit, such as <code>shop</code> = <code>supermarket</code> for all supermarkets in Germany, or <code>category</code> = <code>grocery_store</code> in Overture Maps. <code>Add layer</code> waits while GOAT checks the size of the area.

:::

The licence of the data is shown at the top of the pane: OpenStreetMap is published under the ODbL, Overture Maps under the ODbL, with places under CDLA-Permissive 2.0. Credit the source when you share maps made with it.

  </TabItem>
  <TabItem value="StreetNetwork" label="Street Network" className="tabItemBox">

<code>Street Network</code> cuts the network GOAT routes on to an area and saves it as a street network [bundle](../data/dataset_types#datasets-made-of-several-layers) with its edges and nodes. Every street touching the area is kept whole, with its slope, so routing tools pick the bundle like any other street network and route uphill and downhill as on GOAT's own network. Choose the area as for OpenStreetMap, give the bundle a name under <code>Bundle name</code> and click <code>Add layer</code>. The bundle is added as soon as its edges and nodes are in; its routing graph is built next, and routing tools use it once its status reads <code>Build succeeded</code>. The area can be up to about 1,000 km²; for a larger one the pane says it is too large.

  </TabItem>
  <TabItem value="PublicTransportNetwork" label="Public Transport Network" className="tabItemBox">

<code>Public Transport Network</code> cuts GOAT's public transport network to an area and saves it as a [GTFS](https://www.plan4better.de/en/glossary/gtfs) public transport network [bundle](../data/dataset_types#datasets-made-of-several-layers). Every line that serves a stop in the area is kept whole, with all its trips and every stop they call at, also outside the area, so a trip still runs from its first stop to its last. A stop counts with its station: a platform just outside the area is included when its station is inside it. Choose the area as for OpenStreetMap. Under <code>Modes</code>, choose the modes whose lines are kept; <code>Exclude long-distance lines</code>, on by default, leaves out high-speed and InterCity trains, night trains, long-distance coaches and long ferries, recognised by how far their trips run and how far apart they stop. Give the bundle a name under <code>Bundle name</code> and click <code>Add layer</code>. The bundle is added as soon as its layers are in. Its timetable and its links to GOAT's default street network are built next, which takes a few minutes: its status reads <code>Building</code> until then, and once it reads <code>Build succeeded</code> the bundle works for public transport catchments and heatmaps like an uploaded feed. If the build fails, the status reads <code>Build failed</code> and <code>Rebuild bundle</code> builds it again. The area can be up to about 1,000 km²; for a larger one the pane says it is too large. As lines are kept whole, an area served by very many lines, such as several parts drawn around major stations, is also refused.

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

Click the <img src={require('/img/icons/layer.png').default} alt="Group layers" style={{ maxHeight: "20px", maxWidth: "20px", objectFit: "cover"}}/> <code> Group Layers</code> button on top of the Layers Panel to **create layer groups** that help organize related datasets together. 

<div class="step">
  <div class="step-number">1</div>
  <div class="content">Click the <code>Group Layers</code> button <img src={require('/img/icons/layer.png').default} alt="Group layers" style={{ maxHeight: "20px", maxWidth: "20px", objectFit: "cover"}}/> at the top of the Layers Panel.</div>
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

By clicking on <img src={require('/img/icons/3dots.png').default} alt="Options" style={{ maxHeight: "20px", maxWidth: "20px", objectFit: "cover"}}/> <code>more options</code> icon next to each layer you have further options to <strong>manage and organize</strong> the selected layer.

<div style={{ display: 'flex', justifyContent: 'center' }}>
<img src={require('/img/map/layers/layer_options.webp').default} alt="Layer Options" style={{ maxHeight: "auto", maxWidth: "420px", objectFit: "cover", alignItems: 'center'}}/>
</div>

<p></p>

:::tip tip

Want to change the design of your layers? See [Layer Style](../category/style).  
Only want to visualize parts of your dataset? See [Filter](./filter). 

:::

### Bundles

A [bundle](../data/dataset_types#datasets-made-of-several-layers) shows in a project as a group holding its layers. Its <code>more options</code> menu offers <code>Zoom to</code>, which shows all of its layers, <code>Rename</code> and <code>Remove bundle</code>; a public transport network also offers <code>Explorer</code> and <code>Download</code>.

A street network or public transport network builds the data GOAT routes on from its layers, after an import and after an edit. While that runs, a spinner shows on the bundle's row; if it fails, a warning names the parts that could not be built, for example <code>Build failed: Stop connections</code>. Click either, or the row, to open the bundle's settings. Under <code>Metadata</code>, each part's status reads <code>Building</code>, <code>Build succeeded</code>, <code>Build failed</code> or <code>Build outdated</code>, and <code>Rebuild bundle</code> builds it again. A build that has not finished after an hour counts as failed. Routing tools use a bundle once its status reads <code>Build succeeded</code>.

<code>Download</code> saves a public transport network as a GTFS feed: a `.zip` with the feed's files as the bundle is saved now, which can be uploaded again. It is prepared in the background, like any [dataset download](../workspace/content.md#downloading-a-dataset).

A bundle deleted from your content leaves every project it is in, and comes back to them if you restore it from the Trash.

### Edit Features

Use <code>Edit features</code> from the layer's <code>more options</code> menu to update feature data directly on the map.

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
