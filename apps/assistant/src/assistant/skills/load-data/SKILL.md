---
name: load-data
description: Load features from OpenStreetMap or Overture for a place or the map view into the project as a new layer (playgrounds, supermarkets, bus stops, cycle paths, buildings, land use), or cut GOAT's public transport network to a place as a GTFS bundle for routing there. For example "load all playgrounds in Mannheim from OSM", "get the Overture places that are pharmacies in this view" or "make a public transport network for the Rhein-Neckar region". Also when a search of the catalog and the user's data finds no dataset with the features a question needs.
---

# Load data

Two tools load data from GOAT's own mirrors; both run a job and write, so
each asks for the user's pick in a card first.

- project_fetch_features: OpenStreetMap (`source` osm) or Overture (`source`
  overture) features of one kind for a region or the map view, as a new layer
  of the open project.
- project_fetch_pt_network: GOAT's public transport network for a region or the
  map view, as a GTFS bundle in the project's folder. It is the network routing
  uses there (catchments and heatmaps by public transport), not a map layer: it
  has nothing to style and nothing to count.

## When

- The user asks for OpenStreetMap, OSM, Overture or a network cut: load it.
- A question needs features no dataset holds: search the catalog
  (catalog_search with the place's nuts) and the user's data (core_find) first.
  The catalog's datasets are curated and dated; offer an OSM load only when
  they have nothing for the role, as one option of the data card, labelled with
  the source ("Spielplätze aus OpenStreetMap"): call project_fetch_features
  before the card and put the `value` it answers on that option, so the pick
  of it loads them and no second card asks again.

## How

1. The area: the place's region (catalog_find_region, its `nuts_id` in
   `region`), or `view` true when the user means what the map shows ("hier",
   "in this view"). Destinations people walk or travel to are loaded for the
   region one level up, as the workflow skill says for any dataset.
2. Call the tool with the kind, the conditions and a `name` in the user's
   language that names the source ("Spielplätze (OSM)"). It answers `ask` with
   `confirm`: its `value` and its `facts` (what, where, about how many).
3. Ask with ask_user: one single-select question with one option that
   carries `value` ("Laden", "Load") and one without a value that loads
   nothing, and say the facts in one sentence before it.
4. After the pick, send the same call again: the pick allows exactly that
   call. `loaded` names the new layer (`layer_project_id`, its features);
   `running` means the job still runs and the layer appears when it is done:
   say so and never start it again.
5. On the map page style a loaded layer as the house style says (small muted
   dots for many points; load style-a-map), unless the user asked for more.
6. Say where the data comes from: © OpenStreetMap contributors (ODbL), or
   Overture Maps (places CDLA-Permissive 2.0, the other themes ODbL). OSM is
   mapped by volunteers: it can be incomplete, unevenly from place to place.

A load the tool refuses as too large is narrowed by its conditions or a
smaller area, never split into many loads.

## OpenStreetMap

`kind`: `points` (shops, stops, trees), `lines` (streets, paths, rivers) or
`multipolygons` (parks, buildings, land use, school grounds). A load takes one
kind. Places that are mapped as points and as areas, playgrounds, schools,
Kitas, hospitals, sports pitches and parking above all, need both (Mannheim:
166 playground points, 286 playground areas): two calls with the same
conditions, `points` and `multipolygons`, and one card with a question for
each. Shops, stops and trees are points.

`conditions`: tag keys and values, any of the values (`is`), `is_set` for a
key with any value. Common ones:

| Request | kind | conditions |
| --- | --- | --- |
| supermarkets | points | shop: supermarket |
| bakeries, pharmacies | points | shop: bakery; amenity: pharmacy |
| doctors, hospitals | points | amenity: doctors, clinic; amenity: hospital |
| schools, Kitas | points and multipolygons | amenity: school; amenity: kindergarten |
| playgrounds | points and multipolygons | leisure: playground |
| parks | multipolygons | leisure: park |
| bus stops | points | highway: bus_stop |
| tram and rail stops | points | railway: tram_stop, station, halt |
| bicycle parking, charging stations | points | amenity: bicycle_parking; amenity: charging_station |
| restaurants, cafés | points | amenity: restaurant, cafe |
| cycle paths | lines | highway: cycleway |
| buildings | multipolygons | building: is_set |
| trees | points | natural: tree |

Several kinds of one theme are one condition with several values
(`amenity: restaurant, cafe`); conditions on different keys take `match`
`all` (every one) or `any` (one of them).

## Overture

`kind`: `places`, `buildings`, `land_use`, `land`, `water_areas`,
`waterways`, `infrastructure_points` and the other Overture types. Places are
filtered by `category` (Overture's taxonomy: `supermarket`, `pharmacy`,
`bakery`, `elementary_school`), `basic_category` or `brand`; buildings and the
base themes by `class` and `subtype`. A type takes only its own attributes:
the tool names them when one does not fit.

## Public transport network

project_fetch_pt_network takes the area, the `modes` to keep (none: all) and
`exclude_long_distance` for a regional network. The bundle's timetable and the
walks to and from its stops are built by a job of their own after it, which
takes a while: say that routing with it works once that is done.
