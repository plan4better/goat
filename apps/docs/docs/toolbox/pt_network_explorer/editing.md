---
description: "Edit a public transport network in the PT Network Explorer: create and move stops, draw new lines, add and remove stops along a line, reroute paths, change headways, running times and service span, edit trips, and save the edits into the bundle."
sidebar_position: 1
---

# Editing a Network

<div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center'}}>
  <Video src={require('/img/toolbox/pt_network_explorer/pt_network_explorer_editing.mp4').default} alt="Editing a network in the PT Network Explorer" />
</div>

In the [Explorer](./pt_network_explorer.md), you can also edit a public transport network on the map: **change stops, lines, timetables and trips, see what each change does to trips, vehicles and operating cost, and save the result into the bundle.**

## 1. Explanation

Every edit follows the same steps:

1. **Make the edit** with a tool or action on the map or in a dialog. Until applied, it is a **draft**: the map previews it and the **Apply bar** in the right panel shows what it changes and costs.
2. **Apply it.** It joins the session's **edits list**, where you can undo and redo it.
3. **Save.** `Save` writes the session's edits into the bundle itself, not a copy. Until then, nobody else sees them; afterwards, everyone in the project and every indicator using the bundle gets the edited network.

Edits keep the timetable whole: an inserted stop gets a time on each trip, a new line is timed from the network's speeds, and a new headway moves, adds or removes whole trips. See [Technical details](#4-technical-details).

:::info

You can edit a network if you have **edit permission** on its bundle: you own it, or it is shared with you with `Editor` access (see [Teams & Members](../../sharing/sharing.md)). The edit tools appear once the network, timetables included, has loaded. With `Viewer` access, the Explorer is view-only.

:::

## 2. Example use cases

- Add a stop to a line for a new residential area and see how many trips call there and what it costs.
- Draw a new bus line with its timetable and compare its yearly cost with that of an existing line.
- Run a line every 5 minutes in the morning peak and see how many more vehicles it needs.
- Extend a tram line past its last stop to a new terminus.
- Reroute a bus line around a closed street without changing its timetable.
- Save a network variant and compare its [ÖV-Güteklassen](../accessibility_indicators/oev_gueteklassen.md) or [catchment areas](../accessibility_indicators/catchments.md) with those of the original.

## 3. How to edit the network

### <img src={require('/img/icons/explorer/edit-bar.png').default} alt="" style={{ width: '0.85em', height: '0.85em', marginRight: '0.45em', verticalAlign: '-0.08em' }}/>The edit bar {#the-edit-bar}

The **edit bar** sits at the top of the map and has two rows:

- **Tools**, always shown: for edits on the network as a whole, such as creating a stop or a line.
- **Actions**, shown once you select a line, stop or trip on the map: for edits on that line, stop or trip.

**Tools**

| Tool | Key | What it does |
|------|-----|--------------|
| `Select` | V | Select a line, stop or trip to show its actions. Drag a selected stop to move it. |
| `Stop` | S | Click on the map to create a stop, station or entrance. |
| `Line` | L | Select stops on the map in order to create a line. |
| `Snap` | | On by default: new and changed paths of bus, trolleybus and tram lines follow the streets. |
| `Undo`, `Redo` | Ctrl+Z, Ctrl+Y | Undo or redo the last edit (⌘Z, ⇧⌘Z on a Mac). |
| Edit count | | `No edits` or the number of edits. Opens the [edits list](#the-edits-list-saving-and-discarding). |

**Actions**

With `Select`, click on the map to show the actions of:

- a **line**: `Edit stops`, `Edit path`, `Service` and `Properties`;
- a **stop**: `Properties`, and `Remove from line` if it is on the selected line;
- a **trip** (open in the right panel): `Service` and `Duplicate`.

A right click shows the same actions as a menu. To delete a stop, line or trip, use the red button in its `Properties` or `Service` dialog. In `Edit stops` or `Edit path`, the actions row shows the mode instead, with `Done` to leave it.

A grey hint under the bar says what to do next.

### <img src={require('/img/icons/explorer/stops.png').default} alt="" style={{ width: '0.85em', height: '0.85em', marginRight: '0.45em', verticalAlign: '-0.08em' }}/>Stops, stations and entrances {#stops-stations-and-entrances}

#### Create a stop, station or entrance

<div class="step">
  <div class="step-number">1</div>
  <div class="content">Select the <code>Stop</code> tool and click on the map. Click again or drag the marker to move it.</div>
</div>

<div class="step">
  <div class="step-number">2</div>
  <div class="content">Fill in the fields in the right panel:<ul><li><code>Name</code>: required.</li><li><code>Type</code>: <code>Stop or platform</code> (default), <code>Station</code> or <code>Entrance or exit</code>.</li><li><code>Wheelchair</code>: <code>Unknown</code>, <code>Accessible</code> or <code>Not accessible</code>; in a station, <code>Inherit from station</code>.</li><li><code>Station</code>: optional for a stop or platform (<code>Not in a station</code>), required for an entrance.</li><li><code>In this station</code>, for a station: its stops or platforms. Click stops not yet in a station on the map, or search under <code>Add a stop or platform</code>; the × removes one.</li><li><code>Location</code>: the clicked position as latitude and longitude; type another to move it.</li></ul></div>
</div>

<div class="step">
  <div class="step-number">3</div>
  <div class="content">Click <code>Create stop</code>, <code>Create station</code> or <code>Create entrance</code>.</div>
</div>

A new stop is `Not served` until you add it to a line in [Edit stops](#edit-stops-mode).

#### Edit a stop's properties

Select the stop and choose `Properties` to change its `Name`, `Station`, `Wheelchair` or `Location`; its `Type` is fixed. Click `Apply`. A field change and a move are separate edits: apply one before making the other.

#### Move a stop

Drag a selected stop, or type a new `Location` in its `Properties`. Its trips keep their times, and the paths on either side are redrawn through the new place, along the streets with `Snap`. Stations can't be moved; move their stops instead.

#### Delete a stop, station or entrance

In the stop's `Properties`, click the red `Delete stop`, `Delete station` or `Delete entrance`. The red card lists the `Affected lines` and, for a station, the `Affected stops or platforms` and `Affected entrances or exits` deleted with it.

Trips run past a deleted stop and keep their other times. The delete is refused if a trip would keep fewer than two stops, or start or end at a stop without a time.

### <img src={require('/img/icons/explorer/lines.png').default} alt="" style={{ width: '0.85em', height: '0.85em', marginRight: '0.45em', verticalAlign: '-0.08em' }}/>Lines {#lines}

#### Create a line

<div class="step">
  <div class="step-number">4</div>
  <div class="content">Select the <code>Line</code> tool. The right panel shows <code>New line</code>.</div>
</div>

<div class="step">
  <div class="step-number">5</div>
  <div class="content">Click the line's stops on the map in order, or search for them under <code>Add a stop</code>. The × next to a stop removes it.</div>
</div>

<div class="step">
  <div class="step-number">6</div>
  <div class="content">Enter a <code>Short name</code> or <code>Long name</code> and choose the <code>Mode</code> (default <code>Bus</code>). Optionally set a <code>Colour</code> (six hex digits) and, if the network has several agencies, the <code>Agency</code>.</div>
</div>

<div class="step">
  <div class="step-number">7</div>
  <div class="content">Click <code>Configure schedule</code> to open the <code>Scheduler</code>:<ul><li>Under <code>Days of service</code>, tick the service patterns the line runs on and click <code>Next</code>.</li><li>For each pattern, set the <code>First departure</code>, <code>Last departure</code> and a <code>Headway</code> per time period (empty takes the default shown). Click <code>Done</code>.</li></ul></div>
</div>

<div class="step">
  <div class="step-number">8</div>
  <div class="content">Check the <code>Trips</code> and <code>Running time</code>, then click <code>Create line</code>.</div>
</div>

The line runs both ways along the same stops, timed by the network's average speed for its mode. With `Snap`, bus, trolleybus and tram lines follow the streets; other modes run straight between stops.

#### Edit a line's properties

Select the line and choose `Properties` to change its `Short name`, `Long name`, `Description`, `Mode`, `Agency`, `Colour` or `Text colour`, and click `Apply`. A new mode or agency also changes the line's operating cost, as other cost rates apply.

#### Edit stops mode

Select a line and choose `Edit stops`. The bar's second row shows a direction picker for the direction or variant to edit, and `Done`. Then:

- **Click the line between two stops** for:
  - `Insert existing stop`: pick a stop from the list or on the map, then click `Add stop to line`.
  - `Create new stop`: create a stop at that point; adding it to the line follows as a second edit.
  - `Change running time`: open the [Service](#service-headways-running-time-span-and-speed) dialog for that stretch.
- **Click a stop of the line** for:
  - `Extend line`, at the first or last stop: add stops beyond it and click `Extend line`. Past the last stop, also set the `New destination`.
  - `End line here` or `Start line here`: drop the stops beyond.
  - `Remove stop from line`: trips run past it; the stop itself stays.

An inserted stop gets a time on each trip from its position between its neighbours. The path is redrawn through it unless it already lies on it.

To leave the mode, click `Done` or press Esc. Once you have applied an edit in it, a click on the map away from the line leaves it too.

#### Edit path mode

Select a line, choose `Edit path` and drag the line to reroute it between the stops on either side. Drag again to add points, and double-click a point to remove it. The panel shows how much `longer` or `shorter` the path gets.

`Reroute path` applies it: stops and times stay as they are. With `Snap`, bus, trolleybus and tram lines follow the streets through the points.

#### Delete a line

In the line's `Properties`, click the red `Delete line`. The card shows the `Trips deleted` and `Paths deleted`. If some stops are served by no other line, tick the box below (for example `Delete 3 unused stops`) to delete them too.

### <img src={require('/img/icons/explorer/service.png').default} alt="" style={{ width: '0.85em', height: '0.85em', marginRight: '0.45em', verticalAlign: '-0.08em' }}/>Service: headways, running time, span and speed {#service-headways-running-time-span-and-speed}

Select a line and choose `Service`. Under `What to change`, choose:

- `Headways`: a `New` headway per time period, next to the one it runs at `Now`. Empty periods stay as they are.
- `Running time`: the minutes between stops, `all day` or in one time period. Later stops move by the same amount.
- `Service span`: a new `First departure` or `Last departure`.
- `Speed`: `Slower (−) or faster (+)` by a percentage, `all day` or in one time period.

Choose the `Direction`, click `Next`, tick the `Days of service` it applies to (those running on the Explorer's date are ticked already) and click `Preview`. The Apply bar shows the `Trips a day` and `Peak vehicles` before and after, and the cost; `Edit` goes back to the dialog.

A service edit covers all variants of the direction. Headways can only be set within the line's span: to run earlier or later, change the `Service span`.

### <img src={require('/img/icons/explorer/trips.png').default} alt="" style={{ width: '0.85em', height: '0.85em', marginRight: '0.45em', verticalAlign: '-0.08em' }}/>Trips {#trips}

Open a trip in the right panel, for example by clicking a vehicle or a departure. Its actions are:

- `Service`: change its `Running time` stop by stop, its departure from the first stop under `Service span` (the whole trip moves) or its `Speed`. The red `Delete trip` deletes it.
- `Duplicate`: copy it with a new `Departure from first stop`.

### <img src={require('/img/icons/explorer/preview.png').default} alt="" style={{ width: '0.85em', height: '0.85em', marginRight: '0.45em', verticalAlign: '-0.08em' }}/>Preview and apply an edit {#preview-and-apply-an-edit}

While you make an edit, the map previews it: new paths dotted in the line's colour, replaced parts faint. The **Apply bar** in the right panel shows:

- the edit and what it changes, for example `Added Rathaus to 42 (→ Hauptbahnhof)` and `120 trips · timed automatically, 2 min after the stop before`;
- `Apply to`, for edits on a line: the trips it applies to (see [Apply to](#apply-to));
- for a delete, a red card of what it takes with it; for a service edit, the change in `Trips a day` and `Peak vehicles`;
- the yearly `Operating cost` `Change`, for example `≈ +€12,300 a year`, based on the Explorer's [Settings](./pt_network_explorer.md#settings);
- `Cancel` and the button that applies the edit, such as `Add stop to line` or `Done`, in red for a delete.

If the edit can't be made, the button stays grey and a message says why, for example `A line needs at least two stops.` Mistakes in a field show under the field.

A stop's or line's `Properties` dialog applies its changes directly with `Apply`, without the Apply bar.

`Cancel` or Esc drops the draft, as does switching tools, opening another item or clearing the selection. Applied edits stay.

### <img src={require('/img/icons/explorer/apply-to.png').default} alt="" style={{ width: '0.85em', height: '0.85em', marginRight: '0.45em', verticalAlign: '-0.08em' }}/>Apply to {#apply-to}

Edits that add, remove or reroute stops on a line can apply to:

- a **variant** (`Short turn`, `Express` or `Branch`), if one is picked in the direction picker;
- a **direction**, for example `→ Hauptbahnhof`;
- `Whole line`: both directions, the other way round between the same two stops.

At a station, an edit also covers trips calling at its other stops or platforms.

Each option shows its number of trips. Options whose trips don't call there are greyed out (`None of its trips call here`). Moving or deleting a stop always applies to all its lines (`Stop, all lines`).

### <img src={require('/img/icons/explorer/edits.png').default} alt="" style={{ width: '0.85em', height: '0.85em', marginRight: '0.45em', verticalAlign: '-0.08em' }}/>The edits list, saving and discarding {#the-edits-list-saving-and-discarding}

Click the edit count on the edit bar to open the session's edits, newest first:

- each edit with its change and cost; click one to show it on the map;
- `Undo` on the newest edit;
- `Operating cost change`: the sum of the edits' yearly costs;
- `Discard`: undo all edits, after a confirmation;
- `Save`: write all edits into the bundle.

After saving, the Explorer stays open and the edits can no longer be undone. If saving fails, the edits are kept and a dialog says why. If someone else saved the bundle meanwhile, discard your edits and open the Explorer again.

:::tip

While there are unsaved edits, the `Toolbox` is switched off. To edit the features of a layer, exit the Explorer.

:::

### <img src={require('/img/icons/explorer/leave.png').default} alt="" style={{ width: '0.85em', height: '0.85em', marginRight: '0.45em', verticalAlign: '-0.08em' }}/>Leaving with unsaved edits {#leaving-with-unsaved-edits}

If you exit the Explorer, or leave the map view or the project, with unsaved edits, GOAT asks first: `Save and exit`, `Discard edits` or `Keep editing`.

## 4. Technical details

**Inserted stop.** On each trip, the stop is timed by its share of the path between its neighbours: halfway along, halfway through the time. Times are rounded to the minute and never pass the next stop. Without a time at either neighbour, the new stop stays untimed. Other times don't change. A stop within 15 m of the path (50 m for modes other than bus, trolleybus and tram) is placed on it; otherwise the path is redrawn through it.

**New line.** Departures follow each time period's headway between the first and last departure. The running time comes from the network's average speed for the mode (or all modes, if none), rounded to the minute, at least 1 minute; stops are timed by distance. Default headways are 20 minutes (Early), 10 (AM peak), 15 (Midday), 10 (PM peak), 20 (Evening) and 30 (Night), each from 2 to 120 minutes.

**Extension.** New stops are timed by the line's own average speed in that direction, at least 1 minute after the old terminus.

**Headways and span.** In each time period, the services running then carry the new departures. Each new departure keeps the nearest existing trip within half a headway, moved whole; leftover trips are deleted and gaps get copies of the nearest trip. An earlier first or later last departure adds copies of the outermost trip at the line's headway there; a later first or earlier last departure deletes the trips outside the span.

**Speed.** Each trip's times are scaled from its first departure: at +10%, a 30-minute trip takes 30 × 100 / 110 ≈ 27 minutes. The range is −50% to +100%. A warning appears if trips would average faster than their mode usually runs (80 km/h for buses, 70 for trams, 100 for metro, 200 for rail, 60 for ferries).

**Snap.** Bus, trolleybus and tram paths follow the car route between stops from [OSRM](https://project-osrm.org/) on OpenStreetMap data, through the public service of FOSSGIS ([routing.openstreetmap.de](https://routing.openstreetmap.de)), the same router as the map's car measurement. Being a car route, it doesn't use bus-only roads or lanes. Where no plausible route is found, the stretch is drawn straight and a message says so. Other modes are drawn straight.

**Moving a stop.** Only the path near the stop is redrawn, up to the stops before and after it. A move under 1 m doesn't count as an edit.

**Saving.** A save writes all edits or none. It is refused if someone saved the bundle after you opened it, and stopped after 50 seconds; in both cases nothing is saved.
