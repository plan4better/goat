"""The house style check on the open map: goatlib's ``house_issues`` read from
the map the assistant has read, handed back to the model with the other issues
of a style read or write.

The map's layers are listed in drawing order, top first, with the style each
draws (the one being written replaces the stored one). Only what the stored
styles and the basemap decide is checked; the check never blocks a write.
"""

import asyncio
from collections.abc import Mapping
from typing import Any

from goatlib.style.house_check import MapLayer, house_issues, is_quiet, is_result
from pydantic_ai.exceptions import ToolFailed

from assistant.context import ProjectMapContext, advised_tone
from assistant.maps.state import MapRead
from assistant.styles.view import LEVEL_ORDER, MAX_ISSUES, IssueView
from assistant.tools.project import _recorded_feature_count
from assistant.tools.runtime import ToolEnv

#: Notes given once per layer and answer, whatever the model reads: the colour-blind
#: note and the ones about the rest of the map, the measure, the legend heading,
#: ordered or standard classes and the unlabelled rest.
ONCE = frozenset(
    {
        "red_to_green",
        "several_results",
        "busy_points",
        "count_on_areas",
        "legend_title",
        "ordered_categories",
        "standard_colors",
        "unlabelled_rest",
    }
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


async def counted_points(
    env: ToolEnv, read: MapRead, link: int, document: dict[str, Any] | None
) -> dict[int, int]:
    """Feature counts of the map's visible, loud point layers that core keeps
    none for (a workflow's result, an upload), by layer_project_id: without
    one the check cannot tell hundreds of loud points beside the result
    (`busy_points`). Only when `document`, the style of `link`, draws a
    result; one count request per layer and answer, best effort."""
    geometry = (read.rows.get(link) or {}).get("feature_layer_geometry_type")
    if not isinstance(document, dict) or not is_result(document, geometry):
        return {}
    others = {layer.id: layer for layer in map_layers(read, link, document)}
    wanted: list[tuple[int, str]] = []
    for item in read.tree():
        if item["type"] != "layer" or item["id"] == link or item["id"] not in read.rows:
            continue
        row = read.rows[item["id"]]
        layer_id = row.get("layer_id")
        if (
            row.get("type") != "feature"
            or row.get("feature_layer_geometry_type") != "point"
            or _recorded_feature_count(row) is not None
            or not isinstance(layer_id, str)
            or not _visible(read, item["id"], item["parent_id"])
            or (item["id"] in others and is_quiet(others[item["id"]]))
        ):
            continue
        wanted.append((item["id"], layer_id))

    async def count(layer_id: str) -> None:
        if layer_id in env.feature_counts:
            return
        try:
            reply = await env.call(
                "processes",
                "POST",
                "/processes/feature-count/execution",
                json_body={"inputs": {"collection": layer_id}},
            )
        except ToolFailed:
            return
        value = reply.get("count") if isinstance(reply, dict) else None
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            env.feature_counts[layer_id] = value

    await asyncio.gather(*(count(layer_id) for _, layer_id in wanted))
    return {
        link_id: env.feature_counts[layer_id]
        for link_id, layer_id in wanted
        if layer_id in env.feature_counts
    }


def map_layers(
    read: MapRead,
    link: int,
    document: dict[str, Any] | None,
    counts: dict[int, int] | None = None,
) -> list[MapLayer]:
    """The map's layers, top first; `document` stands for the style of `link`,
    `counts` for the feature counts core keeps none for (``counted_points``)."""
    layers: list[MapLayer] = []
    for item in read.tree():
        if item["type"] != "layer" or item["id"] not in read.rows:
            continue
        row = read.rows[item["id"]]
        # A map service or raster counts too: a result's fill can hide it.
        if row.get("locked") or row.get("type") not in ("feature", "raster"):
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
                geometry=(
                    row.get("feature_layer_geometry_type")
                    if row.get("type") == "feature"
                    else None
                ),
                visible=_visible(read, item["id"], item["parent_id"]),
                document=doc if isinstance(doc, dict) else None,
                features=_feature_count(row, counts, item["id"]),
            )
        )
    return layers


def _feature_count(
    row: Mapping[str, Any], counts: Mapping[Any, int] | None, layer_id: Any
) -> int | None:
    """The count core recorded, or else the one counted; a recorded 0 counts."""
    recorded = _recorded_feature_count(row)
    return recorded if recorded is not None else (counts or {}).get(layer_id)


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
    env: ToolEnv,
    read: MapRead,
    link: int,
    document: dict[str, Any] | None,
    counts: dict[int, int] | None = None,
) -> list[IssueView]:
    """The house style issues of the layer `link` drawing `document`. A once-only
    note already given is left out; `with_house_issues` records the ones shown."""
    if not isinstance(document, dict):
        return []
    page = env.page
    basemap = page.basemap if isinstance(page, ProjectMapContext) else None
    issues = house_issues(
        link,
        map_layers(read, link, document, counts),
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
