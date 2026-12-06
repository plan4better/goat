"""The house style check on the open map: goatlib's ``house_issues`` read from
the map the assistant has read, handed back to the model with the other issues
of a style read or write.

The map's layers are listed in drawing order, top first, with the style each
draws (the one being written replaces the stored one). Only what the stored
styles and the basemap decide is checked; the check never blocks a write.
"""

from typing import Any

from goatlib.style.house_check import MapLayer, house_issues

from assistant.context import ProjectMapContext, advised_tone
from assistant.maps.state import MapRead
from assistant.styles.view import LEVEL_ORDER, MAX_ISSUES, IssueView
from assistant.tools.project import _recorded_feature_count
from assistant.tools.runtime import ToolEnv

#: Notes given once per layer and answer, whatever the model reads: the colour-blind
#: note and the ones about the rest of the map, the measure and the legend heading.
ONCE = frozenset(
    {"red_to_green", "several_results", "busy_points", "count_on_areas", "legend_title"}
)


def _visible(read: MapRead, item_id: int, parent: int | None) -> bool:
    groups = read.group_entries()
    entry = read.entry(item_id)
    if entry is not None and entry.get("visible") is False:
        return False
    parents = {i["id"]: i["parent_id"] for i in read.tree() if i["type"] == "group"}
    while parent is not None:
        group = groups.get(parent)
        if group is not None and group.get("visible") is False:
            return False
        parent = parents.get(parent)
    return True


def map_layers(
    read: MapRead, link: int, document: dict[str, Any] | None
) -> list[MapLayer]:
    """The map's layers, top first; `document` stands for the style of `link`."""
    layers: list[MapLayer] = []
    for item in read.tree():
        if item["type"] != "layer" or item["id"] not in read.rows:
            continue
        row = read.rows[item["id"]]
        if row.get("locked") or row.get("type") != "feature":
            continue
        if item["id"] == link:
            doc = document
        else:
            active = (read.styles.get(item["id"]) or {}).get("active")
            doc = active.get("document") if isinstance(active, dict) else None
        layers.append(
            MapLayer(
                id=item["id"],
                name=str(row.get("name") or f"layer {item['id']}"),
                geometry=row.get("feature_layer_geometry_type"),
                visible=_visible(read, item["id"], item["parent_id"]),
                document=doc if isinstance(doc, dict) else None,
                features=_recorded_feature_count(row),
            )
        )
    return layers


def with_house_issues(
    env: ToolEnv, link: int, issues: list[IssueView], house: list[IssueView]
) -> list[IssueView]:
    """The check's `issues` and the `house` issues in one list of at most
    `MAX_ISSUES`, errors first, then warnings, then info. The house issues have
    their room (the others are cut for them, never the other way round), so a
    warning such as `result_covered` is not lost behind a long list. A once-only
    note counts as given only when it is in the list that is returned."""
    house = house[:MAX_ISSUES]
    merged = [*issues[: MAX_ISSUES - len(house)], *house]
    merged.sort(key=lambda issue: LEVEL_ORDER[issue.level])
    for issue in merged:
        if issue.code in ONCE and any(issue is h for h in house):
            env.notes_given.add(f"house:{issue.code}:{link}")
    return merged


def house_views(
    env: ToolEnv, read: MapRead, link: int, document: dict[str, Any] | None
) -> list[IssueView]:
    """The house style issues of the layer `link` drawing `document`. A once-only
    note already given is left out; `with_house_issues` records the ones shown."""
    if not isinstance(document, dict):
        return []
    page = env.page
    basemap = page.basemap if isinstance(page, ProjectMapContext) else None
    issues = house_issues(
        link,
        map_layers(read, link, document),
        basemap_tone=advised_tone(basemap) if basemap is not None else None,
        imagery=bool(basemap.imagery) if basemap is not None else False,
    )
    views: list[IssueView] = []
    for issue in issues:
        if issue.code in ONCE:
            key = f"house:{issue.code}:{link}"
            if key in env.notes_given:
                continue
        views.append(
            IssueView(
                level=issue.level,
                code=issue.code,
                path=issue.path,
                message=issue.message,
            )
        )
    return views
