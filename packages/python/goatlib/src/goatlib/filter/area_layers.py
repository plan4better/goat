"""A dataset step's area filter: a region and/or the features of other project
layers.

The step stores one area row among its filter rows (`is_area_row`, the row with
id "area"): an optional region/shape geometry as GeoJSON text plus `layers`,
references to project layers, each with an optional condition (stored rows, as
the step's own filter). A feature is kept when it touches the geometry or any
layer's features. The area row holds for every other row of the filter, also
when those are matched with "or".

The runner turns a row with layers into a reference node in the CQL
(`area_ref_node`): `{"type": "AreaLayers", "ref": "<key>"}` and nothing else.
The layers themselves travel out of band, as the run's `area_filters` tool
input the runner builds from the stored rows, and the export of the layer
resolves the reference there and applies it as a spatial join
(`ExportMixin` in `goatlib.tools.base`). A filter written by a person can
therefore never name layers: a node that carries anything but a reference is
refused wherever it is read.

Standard library only: the processes check and core import it too.
"""

import json
from typing import Any

NODE_TYPE = "AreaLayers"
AREA_ROW_ID = "area"
# Nested filters (an area layer's condition) are read no deeper than this.
MAX_DEPTH = 8


def is_area_row(expression: Any) -> bool:
    """A stored filter row that is the step's area. One definition for the
    runner, the checks and the web: the row with id "area", whether it holds a
    region, layers or both."""
    return isinstance(expression, dict) and expression.get("id") == AREA_ROW_ID


def area_rows(filter_config: Any) -> list[dict[str, Any]]:
    """The area rows of a stored dataset filter (more than one is a mistake
    the runner and the check report, never one it drops)."""
    if not isinstance(filter_config, dict):
        return []
    rows = filter_config.get("expressions")
    if not isinstance(rows, list):
        return []
    return [row for row in rows if is_area_row(row)]


def row_layers(row: dict[str, Any]) -> list[dict[str, Any]]:
    """The layer references of an area row."""
    layers = row.get("layers")
    if not isinstance(layers, list):
        return []
    return [ref for ref in layers if isinstance(ref, dict)]


def row_geometry(row: dict[str, Any]) -> dict[str, Any] | None:
    """The row's own geometry (regions, shapes), None when it has none."""
    value = row.get("value")
    if isinstance(value, str) and value.strip():
        value = json.loads(value)
    return value if isinstance(value, dict) and value else None


def layer_refs(filter_config: Any) -> list[dict[str, Any]]:
    """The layer references of a stored dataset filter's area rows."""
    refs: list[dict[str, Any]] = []
    for row in area_rows(filter_config):
        refs.extend(row_layers(row))
    return refs


def node_area_refs(node: Any) -> list[dict[str, Any]]:
    """The layer references of a workflow dataset node's area filter, as the
    live dicts of `node` (so a caller that owns a copy can rewrite them)."""
    data = node.get("data") if isinstance(node, dict) else None
    if not isinstance(data, dict) or data.get("type") != "dataset":
        return []
    return layer_refs(data.get("filter"))


def area_ref_node(key: str, attribute: str = "geom") -> dict[str, Any]:
    """The CQL node the runner writes for an area of layers: only a key into
    the run's `area_filters`."""
    return {
        "op": "s_intersects",
        "args": [{"property": attribute}, {"type": NODE_TYPE, "ref": key}],
    }


def area_spec(
    geometry: dict[str, Any] | None, layers: list[dict[str, Any]]
) -> dict[str, Any]:
    """What a reference stands for, in the run's `area_filters`: layers are
    `{"layer_id", "filter"}` with `filter` as CQL or None."""
    return {"geometry": geometry, "layers": layers}


def is_area_node(node: Any) -> bool:
    args = node.get("args") if isinstance(node, dict) else None
    return (
        isinstance(node, dict)
        and node.get("op") == "s_intersects"
        and isinstance(args, list)
        and len(args) == 2
        and isinstance(args[1], dict)
        and args[1].get("type") == NODE_TYPE
    )


def is_ref_node(node: Any) -> bool:
    """An area node that is only a reference, as the runner writes it."""
    return (
        is_area_node(node)
        and set(node["args"][1]) == {"type", "ref"}
        and isinstance(node["args"][1]["ref"], str)
    )


def contains_area_node(data: Any, *, only_forged: bool = False) -> bool:
    """Whether JSON holds an area node anywhere, at any depth (a dict with
    type "AreaLayers"). With `only_forged`, whether it holds one that is not a
    plain reference: those can only be written by hand."""
    stack = [data]
    seen = 0
    while stack:
        item = stack.pop()
        seen += 1
        if seen > 200_000:
            return True  # too large to read: treated as holding one
        if isinstance(item, dict):
            if item.get("type") == NODE_TYPE and not (
                only_forged and set(item) == {"type", "ref"}
            ):
                return True
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
        elif isinstance(item, str) and NODE_TYPE in item:
            # A spatial row's value is JSON text; a node cannot hide in it.
            try:
                stack.append(json.loads(item))
            except ValueError:
                pass
    return False


def split_area_nodes(
    cql: Any,
) -> tuple[Any, list[str]]:
    """The filter without its area references, and their keys.

    Only the filter itself or a direct argument of a top-level `and` can be an
    area reference; one anywhere else (under `or` or `not`), or a node that is
    more than a reference, raises ValueError, never gets ignored.
    """
    if not cql:
        return cql, []
    if not isinstance(cql, dict):
        # JSON text (`checked_cql_filter` reads it too): a node cannot hide in it.
        if isinstance(cql, str) and NODE_TYPE in cql:
            raise ValueError("An area of layers cannot be written into a filter.")
        return cql, []
    if contains_area_node(cql, only_forged=True):
        raise ValueError("An area of layers cannot be written into a filter.")
    if is_ref_node(cql):
        return None, [cql["args"][1]["ref"]]
    if cql.get("op") == "and" and isinstance(cql.get("args"), list):
        refs = [a["args"][1]["ref"] for a in cql["args"] if is_ref_node(a)]
        rest = [a for a in cql["args"] if not is_ref_node(a)]
        if any(contains_area_node(a) for a in rest):
            raise ValueError("An area of layers can only be combined with and.")
        if not refs:
            return cql, []
        if not rest:
            return None, refs
        return (rest[0] if len(rest) == 1 else {**cql, "args": rest}), refs
    if contains_area_node(cql):
        raise ValueError("An area of layers can only be combined with and.")
    return cql, []
