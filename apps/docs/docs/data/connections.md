---
sidebar_position: 4
sidebar_label: Connections
description: "Saved connections to WMS, WMTS, XYZ, COG and WFS services: create one, add a sign-in, add its layers, share it, show it in published projects, and delete or restore it."
---

# Connections

A **connection** is a saved way to reach one external service: a **WMS**, a **WMTS**, an **XYZ Tiles** template, a **Cloud Optimized GeoTIFF (COG)** or a **WFS**. GOAT keeps its address and, if the service needs one, its sign-in, so you and the people you share it with can add its layers to any project without entering the address again.

- **Live** (WMS, WMTS, XYZ Tiles, COG): the layers are drawn from the service every time the map loads. Nothing is copied into GOAT.
- **Copy** (WFS): the features are imported into GOAT as a dataset, which you can style, filter and analyse like an upload.

Connections are content, like datasets and projects: each one lives in a space, is listed on the [Content page](../workspace/content.md) under the type <code>Connections</code>, and can be shared, renamed and deleted.

## Where to find them {#rail}

Connections are created and opened in the dialog for connecting data: in a project, click <code>+ Add layer</code> and choose <code>Connect data</code> (see [Layers](../map/layers.md)). The list on its left shows:

- <code>Pinned</code>: the connections you pinned (only once you have pinned one).
- <code>Recent</code>: the last three connections you used.
- <code>All connections</code>: every connection you can open, with their number.
- <code>New connection</code>: connect a service you have not saved yet.
- <code>Provided by GOAT</code>: OpenStreetMap, Overture Maps and GOAT's networks, described on the [Layers](../map/layers.md) page.

A shared connection, yours included, shows a people icon; its tooltip says who it is shared with, for example <code>Shared with Team A</code>.

A connection that is not yours names its owner under its name: the person whose connection it is, or the team or organization whose space it is in, for example <code>Owned by Ana Roth · maps.example.org</code>.

## Create a connection {#create}

<div class="step">
  <div class="step-number">1</div>
  <div class="content">In the list on the left, click <code>New connection</code>.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Under <code>Paste a link</code>, paste the address of the service and click <code>Detect</code>: a GetCapabilities link of a WMS, WMTS or WFS, a tile template with z, x and y placeholders, or the link to a <code>.tif</code> file. GOAT works out the type from the link. Or pick the type from the tiles below it, under <code>Web services</code>: WMS, WMTS, WFS, XYZ tiles or COG. Tiles marked <code>Soon</code>, and the groups <code>Databases</code>, <code>Cloud storage</code> and <code>Files and sheets</code>, cannot be chosen yet.</div>
</div>

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Check the <code>Service address</code>. The line below it says what GOAT found, for example <code>Detected WMS 1.3.0 · 12 layers</code>.</div>
</div>

<div class="step">
  <div class="step-number">4</div>
  <div class="content">Many map servers run a WFS at the same address as their WMS. Then the form says so, for example <code>The same server also runs a WFS (WFS 2.0.0, 4 feature types).</code>, and you choose <code>Show live (WMS)</code> to draw its maps or <code>Import features (WFS)</code> to copy its features into GOAT.</div>
</div>

<div class="step">
  <div class="step-number">5</div>
  <div class="content">Give the connection a name and, if the service needs one, choose a <code>Sign-in</code> (see [Sign-in](#sign-in)).</div>
</div>

<div class="step">
  <div class="step-number">6</div>
  <div class="content">Click <code>Connect</code>. GOAT reads the service, saves the connection and opens it with its layers.</div>
</div>

The line under the name says where the connection is kept, for example <code>Saved in My Content.</code> In a team or organization space it adds <code>Members can use it. The password or key stays hidden.</code> A connection created in a project goes to the project's space; one created from the Content page goes to the space shown there.

If one of your spaces already holds a connection with the same address and type, the form says <code>You already have this connection</code> and offers <code>Open it</code>. If someone else's connection to that address is shared with you, it says <code>A connection to this address is already shared with you</code> and also offers <code>Open it</code>. You can still create your own either way, for example to use another account.

If GOAT cannot connect, the form keeps what you entered and says what happened, for example <code>The service cannot be reached.</code>, <code>The service refused the sign-in</code>, <code>This address is not a WMS service.</code>, <code>GOAT does not read this document.</code> or <code>GOAT cannot reach this address.</code> When the service sent an error text of its own, it follows as <code>The service answered: …</code>

### Shown by your browser or through GOAT {#delivery}

- **Without a sign-in**, your browser loads the maps straight from the service, as for any web map (a COG is the exception, see below). A service that only your own network reaches, such as a WMS on your intranet, therefore works too: your browser loads it, and also reads its list of layers for GOAT.
- **Some services do not allow web apps to load them.** GOAT then shows them through its own server, and the form says <code>Shown through GOAT because the service does not allow direct access from browsers</code>. If your GOAT installation cannot do that either, the form says <code>This service does not allow direct access from browsers, and this server cannot route it through GOAT.</code>
- **With a sign-in**, a connection is always shown through GOAT, so the password or key never reaches a browser.
- **A COG** is drawn by GOAT, like every COG layer: GOAT's server reads the file in pieces where it is stored and sends the map tiles. Your browser must be able to load the file too when you connect it; a COG your browser cannot load cannot be connected yet.
- **A WFS** is copied by GOAT's server, so it must be reachable from there.

Layers shown through GOAT count as data traffic, like your own layers. Layers your browser loads directly from the service do not.

## Sign-in {#sign-in}

Under <code>Sign-in</code>, choose:

- <code>None</code>: the service needs no sign-in.
- <code>User and password</code>: enter the <code>User</code> and the <code>Password</code>.
- <code>API key</code>: enter the <code>Key</code>. Under <code>More options</code>, <code>Send as</code> says whether GOAT sends it as a <code>Query parameter</code> or a <code>Header</code>, and <code>Name</code> is the name of that parameter or header (<code>apikey</code> unless you change it).

Good to know:

- A sign-in needs an https address: over plain http the form says <code>A sign-in needs an https address.</code> Your administrator can allow plain http for services in your own network.
- A COG has no sign-in.
- The password or key is stored encrypted, and nobody can read it back, you included. When you edit the connection, the field shows <code>Password saved</code> or <code>Key ending 1234</code>.
- A service whose tiles come from another server than its address cannot be shown with a sign-in: <code>Its tiles come from another server, so GOAT cannot show it with the sign-in.</code>
- If there is no sign-in to choose and the form says <code>Sign-in needs a secrets key on this server</code>, your GOAT installation has no key yet to encrypt sign-ins with. Connections without a sign-in work. Ask your administrator; self-hosted installations set it as described in the [configuration reference](../self_hosting/docker_compose/configuration.md#connections).

### A key in the address {#key-in-address}

Some addresses carry a key as a parameter, for example `https://tiles.example.com/{z}/{x}/{y}.png?apikey=abc123`. GOAT keeps such an address as you entered it and shows: <code>This address contains a key. Everyone who can see the layer can read it. To keep it hidden, choose API key under Sign-in.</code>

The address, key included, is visible to everyone who can see its layers, in the project and on a published map. To keep the key hidden, remove it from the address and enter it under <code>Sign-in</code> as an <code>API key</code> instead. GOAT does not move it for you: the browser keys of commercial basemaps are meant to be public, are tied to the website that sends them, and often do not work through GOAT.

## Add its layers {#add-layers}

Opening a connection shows its name, a <code>Live</code> or <code>Copy</code> badge, and a line with the type, the host and when GOAT last checked the service, such as <code>WMS · maps.example.org · checked 2 hours ago</code>. Below are the service's layers, with a search, checkboxes and a preview of the layer you click.

<div class="step">
  <div class="step-number">1</div>
  <div class="content">Tick the layers you want. For a WMS you can tick several; GOAT draws them as one layer.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Click the button at the bottom, which names how many layers you ticked, for example <code>Add 3 layers</code>.</div>
</div>

The line beside the button says how the layers will be shown: <code>Shown live from the server. Nothing is copied into GOAT.</code>, <code>Shown live through GOAT. The sign-in stays on the server.</code>, or for a WFS <code>Imported into GOAT as a copy.</code>

GOAT keeps the list of layers once it has read it, so the connection opens without waiting. <code>Refresh layer list</code> in the connection's menu reads it again, for example after the provider has added layers.

## All connections {#all-connections}

<code>All connections</code> lists every connection you can open, with its name and host (and its owner when it is not yours), <code>Type</code>, <code>Shared with</code>, <code>Status</code> and <code>Last used</code>. The status is <code>Working</code>, <code>Not reachable</code>, <code>Sign-in needed</code> or <code>Unknown</code>.

- Search with <code>Search by name, type or address</code>, and filter with <code>All</code>, <code>Mine</code> or <code>Shared with me</code>.
- A line above the table counts the failing ones, for example <code>2 connections are not working</code>.
- Pin a connection to keep it at the top of the list on the left, under <code>Pinned</code>.
- The menu of a row offers <code>Rename</code>, <code>Share</code>, <code>Edit address and sign-in</code> and <code>Delete</code>, as far as your role allows.

A connection that has been failing for a while says so when you open it, for example <code>Not reachable for 3 days.</code>, followed by what the service answered and in how many projects its layers show a missing-source message, with a button to <code>Edit address</code>.

## Edit address and sign-in {#edit}

Editors open <code>Edit address and sign-in</code> from the connection's menu. It is the form you created the connection with:

- Leave the password or key field empty to keep the stored one.
- When the new address is on another host, the sign-in must be entered again: <code>A new host needs the sign-in again.</code> The stored sign-in never goes to another server.
- When you save, GOAT reads the service at the new address and updates every layer drawn from the connection. A layer whose part of the service is gone shows <code>No longer offered by the service</code>.

## Share a connection {#share}

Share a connection like a dataset: <code>Share</code> in its menu opens the Share dialog with the tabs <code>People</code> and <code>Teams</code>; a connection has no public tab. The dialog says: <code>People with access can add its layers. Editors can change the address and sign-in. Nobody can see the password or key.</code>

| Role | What it allows |
|---|---|
| <code>Viewer</code> | Open the connection, browse its layers and add them to projects you may edit. |
| <code>Editor</code> | Also rename it, change its address and sign-in, share it and set <code>Can be shown in published projects</code>. |
| <code>Owner</code> | Also delete it and restore it from the Trash. In <code>My Content</code> that is you; in a team or organization space, the space's owner or an admin. |

Nobody sees a stored password or key, nor, below editor, the user name. In a team or organization space, the members can use a connection like the space's datasets; mark it <code>Restricted</code> to limit it to the people it is shared with.

## Published projects {#published-projects}

- **Layers without a sign-in that browsers may load**, and COG layers, show on a published map as they do in the project.
- **Layers shown through GOAT** (a connection with a sign-in, or a service browsers may not load) show on a published map only when an editor has turned on <code>Can be shown in published projects</code> in <code>Edit address and sign-in</code>: <code>Anyone with the link to a published project sees these maps. The sign-in stays hidden.</code> The sign-in itself is never shown.

Without that setting, these layers show <code>Not shared for public use</code> on the published map, and the Public tab of the Share dialog warns before you publish, for example <code>2 layers come from connections that are not shared for public use.</code> Inside your organization, everyone who may see such a layer sees it either way. Turning the setting off takes up to 15 minutes to reach maps that are already open.

See [Public Sharing](../sharing/public.md) for publishing a project.

## When a layer cannot be shown {#layer-states}

A layer from a connection that cannot be drawn shows one line in the Layers panel instead of its legend:

- <code>Source missing</code>: its connection has been deleted.
- <code>Sign-in needed</code>: the service refused the stored sign-in, or the connection came with an imported project and nobody has entered its sign-in yet.
- <code>No longer offered by the service</code>: the service no longer has the part this layer shows.
- <code>Not shared for public use</code>: see [Published projects](#published-projects).

Where you may open the connection, the line offers <code>Open connection</code>.

## Delete a connection {#delete}

Only the space's owner or an admin can delete a connection (in <code>My Content</code>, that is you). <code>Delete</code> in the connection's menu asks before it deletes. It says how many layers use the connection, for example <code>3 layers in 2 projects use this connection. They will stop loading and show a missing source message.</code>, and for a shared connection who loses it, for example <code>Team A will no longer be able to use it.</code> Confirm with <code>Delete connection</code>.

- The connection goes to its space's [Trash](../sharing/sharing.md#trash), where it can be restored for 30 days; its layers then load again.
- Once it is removed for good, its layers stay in their projects and show <code>Source missing</code> until you remove them.
- Layers copied from a WFS keep their features, since the copy is in GOAT; only refreshing them from the service no longer works.

:::info Layers added before connections existed

Layers that were added from a service before GOAT had connections have been linked to connections automatically: one per service, space and owner, named after the host and the type, such as <code>maps.example.org (WMS)</code>. They draw exactly as before. Rename, share or edit these connections like any other.

:::
