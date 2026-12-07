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
- After about eight look-ups in all, decide: use what fits, or ask once with
  the candidates you have. More searches with other words rarely find more.
- Before you use a dataset for a role, read what its fields mean in its
  catalog record (catalog_get_record): a field's description says what it
  holds. Never guess a field's meaning from its name.
- A dataset added to the project comes with its fields and feature count
  (project_add_catalog_layer, project_add_dataset): read nothing more about it,
  unless its copy is still running (no `fields`).
  For layers already in the project, project_get_layers with `with_fields`
  lists every layer's fields and counts in one call.
- Data can be incomplete, unevenly from place to place (crowd-sourced data
  such as OpenStreetMap in particular): say so when a result depends on it.
