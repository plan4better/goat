# Finding data

## How to search

- First list every role the answer needs: what is counted or reached, from
  where, for whom, and the areas it is given per (districts, municipalities:
  their polygons) or the place's boundary a tool needs. Every role is
  searched now and asked in the one card, never in a second one.
- Find the place with catalog_find_region once. Then search every dataset
  the question needs in the same round, in parallel: one catalog_search per
  role (residents, the destinations, a boundary) with the place's nuts and the
  topic's German and English words, and one core_find when the user may have
  their own data. Never one role after another.
- A bundle (several datasets under one title, such as land use by type) is
  offered as one option; after the pick, add only the members the answer
  uses, each by its id (catalog_get_record lists them), never the whole
  bundle of many layers.
- A dataset the user named in the message is a candidate like any other:
  it goes into the card as the recommended option, and nothing is added
  before the pick (an add before it is refused).
- After about eight look-ups in all, decide: use what fits, or ask once with
  the candidates you have. More searches with other words rarely find more.
- When neither the catalog nor the user's data has the features a role needs
  (playgrounds, bus stops, cycle paths), load the skill load-data and call
  project_fetch_features: its answer names a value; offer it on the role's
  option in the one card ("Spielplätze aus OpenStreetMap, etwa 400"), so the
  pick loads them with no second card.
- Before you use a dataset for a role, read what its fields mean in its
  catalog record (catalog_get_record): a field's description says what it
  holds. Never guess a field's meaning from its name.
- A dataset added to the project comes with its fields and feature count
  (project_add_catalog_layer, project_add_dataset): read nothing more about it,
  unless its copy is still running (no `fields`).
  For layers already in the project, project_get_layers with `with_fields`
  lists every layer's fields and counts in one call.
- A map service or raster (WMS, a hazard or hint map) is a picture: no step
  reads it, so it is never one of a card's data options. When the question
  asks to see what it shows, ask in a question of its own in the same card
  (show it or not) and add it once picked; say it can only be looked at.
  Call nothing part of the project before it was added.
- Data can be incomplete, unevenly from place to place (crowd-sourced data
  such as OpenStreetMap in particular): say so when a result depends on it.
