"""Where a layer's columns are used (connectors phase 2 spec 12.6, P8).

A refresh that would drop a column holds when something still names it; the
Review dialog lists those places and offers a replacement where the reference
is a plain field reference. core's Review route and the refresh job both call
:func:`columns_in_use`, so the two always agree.

The check is conservative: a column counts as used when its name occurs in a
document that belongs to the layer, as a JSON string value, as an object key,
or as a placeholder of a template string (``{name}`` in a label,
``{{ name }}`` in popup HTML, ``{feature.name}`` in a report). A false
positive asks a person; a direct field reference is never missed. A column
named like a structural key of these documents (``type``, ``name``) therefore
counts as used wherever such a key occurs.

The documents read, per place kind (table and column):

- ``style``: ``layer_style.document`` (GOAT Style) of the dataset
  (``layer_id``) and of every named style of each of its project layers
  (``layer_style.layer_project_id``), without the label parts and the popup;
  the pre-GOAT-Style ``layer.properties`` and ``layer_project.properties``
  without ``text_label``, ``popup`` and ``interaction``.
- ``labels``: every ``label`` object of those documents (``symbol.label``,
  a rule's label) and the legacy ``text_label``.
- ``popup``: ``popup`` of those documents and the legacy ``interaction``.
- ``filter``: ``layer_project.query`` (CQL2-JSON).
- ``table``: ``layer.other_properties`` and ``layer_project.other_properties``
  (``table_config``: frozen columns, column widths).
- ``widget``: dashboard widgets in ``project.builder_config`` whose
  ``setup.layer_project_id`` is one of the layer's project layers, the
  dashboard search (``settings.search.layers``) and
  ``layer_project.charts``.
- ``project_filter``: dashboard filter widgets (``config.type`` ``filter``)
  on one of the layer's project layers, or targeting one through
  ``options.target_layers``; only the targeting entry is read then.
- ``report``: ``report_layout.config`` elements bound to one of the layer's
  project layers, and the atlas when its coverage is one.
- ``workflow``: ``workflow.config`` dataset nodes reading the layer
  (``data.layerId``, or ``data.projectLayerId`` one of its project layers),
  their filter, and every node downstream of them along the edges (their
  columns reach those nodes).

Inside a widget, report element or atlas, a part bound to another layer's
project layer (an other ``layer_project_id``) is not read. Projects in the
trash and hidden template copies count: either can come back.

Pure standard library: core imports this on its slim image. The caller passes
an asyncpg connection (core its SQLAlchemy session's driver connection) and
the schema (core's ``customer``; tests a scratch one).
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass
from typing import Any, Literal, get_args
from uuid import UUID

PlaceKind = Literal[
    "style",
    "labels",
    "filter",
    "popup",
    "table",
    "project_filter",
    "widget",
    "report",
    "workflow",
]

_KIND_ORDER = {kind: i for i, kind in enumerate(get_args(PlaceKind))}
#: Plain field references the Review dialog can point at another column.
_REPLACEABLE = frozenset({"style", "labels", "filter", "popup"})
_SCHEMA_NAME = re.compile(r"[a-z_][a-z0-9_]*")
#: A placeholder: `{name}`, `{{ name }}`, `{feature.name}`, `{{@feature.name}}`,
#: `{{ name | filter }}`.
_PLACEHOLDER = re.compile(r"\{+([^{}]*)\}+")
#: Keys of a workflow node's data that describe the node, not its settings.
_NODE_META = frozenset(
    {
        "type",
        "label",
        "layerName",
        "layerId",
        "projectLayerId",
        "geometryType",
        "layerType",
        "processId",
        "status",
        "error",
        "jobId",
        "outputLayerId",
    }
)


@dataclass(frozen=True)
class ColumnPlace:
    """A place that names a column, as the Review dialog lists it."""

    kind: PlaceKind
    project_id: UUID | None
    project_name: str | None
    workflow_id: UUID | None
    #: e.g. "Labels of Spielplätze in project Grünflächenplan".
    label: str


def replaceable(place: ColumnPlace) -> bool:
    """Whether the Review dialog offers a replacement column for the place
    (labels, popup, style, filter); any other place gets a link only."""
    return place.kind in _REPLACEABLE


def _placeholder_names(text: str) -> Iterator[str]:
    for match in _PLACEHOLDER.finditer(text):
        name = match.group(1).split("|", 1)[0].strip().lstrip("@")
        yield name
        if name.startswith("feature."):
            yield name[len("feature.") :]


def field_names_in(document: Any, columns: Collection[str]) -> set[str]:
    """Every column of ``columns`` whose name occurs in ``document``: as a JSON
    string value, as an object key, or as a template placeholder in a string."""
    wanted = set(columns)
    found: set[str] = set()
    if not wanted:
        return found
    stack = [document]
    while stack:
        node = stack.pop()
        if isinstance(node, str):
            if node in wanted:
                found.add(node)
            if "{" in node:
                found.update(n for n in _placeholder_names(node) if n in wanted)
        elif isinstance(node, Mapping):
            for key, value in node.items():
                if isinstance(key, str) and key in wanted:
                    found.add(key)
                stack.append(value)
        elif isinstance(node, (list, tuple)):
            stack.extend(node)
    return found


# Splitting documents into places


def _json(value: Any) -> Any:
    """A JSONB value as Python: asyncpg returns text without a codec."""
    if isinstance(value, (str, bytes, bytearray)):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _style_parts(document: Any) -> list[tuple[PlaceKind, Any]]:
    """A style document (GOAT Style or legacy properties) as its style, label
    and popup parts."""
    if not isinstance(document, Mapping):
        return [("style", document)]
    labels: list[Any] = []
    popup: list[Any] = []
    rest: dict[str, Any] = {}
    for key, value in document.items():
        if key == "text_label":
            labels.append(value)
        elif key in ("popup", "interaction"):
            popup.append(value)
        else:
            rest[key] = _without_labels(value, labels)
    return [("style", rest), ("labels", labels), ("popup", popup)]


def _without_labels(node: Any, labels: list[Any]) -> Any:
    """``node`` without its ``label`` objects, which go to ``labels``."""
    if isinstance(node, Mapping):
        kept = {}
        for key, value in node.items():
            if key == "label" and isinstance(value, Mapping):
                labels.append(value)
            else:
                kept[key] = _without_labels(value, labels)
        return kept
    if isinstance(node, list):
        return [_without_labels(item, labels) for item in node]
    return node


def _lp_id(node: Any) -> int | None:
    if isinstance(node, Mapping):
        value = node.get("layer_project_id")
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def _binds(node: Any, ids: Collection[int]) -> bool:
    """Whether any object in ``node`` names one of ``ids`` as its project layer."""
    stack = [node]
    while stack:
        item = stack.pop()
        if isinstance(item, Mapping):
            if _lp_id(item) in ids:
                return True
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return False


def _own(node: Any, ids: Collection[int]) -> Any:
    """``node`` without the objects inside it bound to another project layer."""
    if isinstance(node, Mapping):
        return {
            key: _own(value, ids)
            for key, value in node.items()
            if not (_lp_id(value) is not None and _lp_id(value) not in ids)
        }
    if isinstance(node, list):
        return [
            _own(item, ids)
            for item in node
            if not (_lp_id(item) is not None and _lp_id(item) not in ids)
        ]
    return node


def _widgets(node: Any) -> Iterator[Mapping[str, Any]]:
    """Every dashboard widget in a builder config, wherever it sits."""
    stack = [node]
    while stack:
        item = stack.pop()
        if isinstance(item, Mapping):
            if item.get("type") == "widget" and isinstance(item.get("config"), Mapping):
                yield item
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)


def _dashboard_parts(
    config: Any, ids: Collection[int], dashboard: str
) -> Iterator[tuple[PlaceKind, str, Any]]:
    """(kind, label, document) of a dashboard's widgets and search bound to
    one of ``ids``; ``dashboard`` names it ("the dashboard of project X")."""
    if not isinstance(config, Mapping):
        return
    for widget in _widgets(config.get("interface")):
        cfg = widget["config"]
        setup = cfg.get("setup") if isinstance(cfg.get("setup"), Mapping) else {}
        title = setup.get("title") if isinstance(setup.get("title"), str) else ""
        is_filter = cfg.get("type") == "filter"
        name = "Filter" if is_filter else "Widget"
        what = f'{name} "{title}"' if title else f"A {name.lower()}"
        label = f"{what} in {dashboard}"
        kind: PlaceKind = "project_filter" if is_filter else "widget"
        if _lp_id(setup) in ids:
            yield kind, label, _own(cfg, ids)
        elif is_filter:
            options = cfg.get("options")
            targets = (
                options.get("target_layers") if isinstance(options, Mapping) else None
            )
            mine = [t for t in targets or [] if _lp_id(t) in ids]
            if mine:
                yield "project_filter", label, mine
        elif _binds(cfg, ids):
            yield kind, label, _own(cfg, ids)
    settings = config.get("settings")
    search = settings.get("search") if isinstance(settings, Mapping) else None
    layers = search.get("layers") if isinstance(search, Mapping) else None
    mine = [entry for entry in layers or [] if _lp_id(entry) in ids]
    if mine:
        yield "widget", f"Search of {dashboard}", mine


def _report_parts(config: Any, ids: Collection[int]) -> Iterator[Any]:
    """The parts of a report layout bound to one of ``ids``."""
    if not isinstance(config, Mapping):
        return
    atlas = config.get("atlas")
    if isinstance(atlas, Mapping) and _lp_id(atlas.get("coverage")) in ids:
        yield atlas
    for element in config.get("elements") or []:
        if _binds(element, ids):
            yield _own(element, ids)


def _workflow_parts(config: Any, layer_id: UUID, ids: Collection[int]) -> Iterator[Any]:
    """The settings of the workflow nodes reading the layer and of every node
    downstream of them."""
    if not isinstance(config, Mapping):
        return
    nodes = {
        node.get("id"): node
        for node in config.get("nodes") or []
        if isinstance(node, Mapping)
    }
    edges: dict[Any, list[Any]] = {}
    for edge in config.get("edges") or []:
        if isinstance(edge, Mapping):
            edges.setdefault(edge.get("source"), []).append(edge.get("target"))
    reading = [
        node_id
        for node_id, node in nodes.items()
        if isinstance(data := node.get("data"), Mapping)
        and (
            data.get("layerId") == str(layer_id)
            or (
                isinstance(data.get("projectLayerId"), int)
                and data.get("projectLayerId") in ids
            )
        )
    ]
    seen: set[Any] = set()
    while reading:
        node_id = reading.pop()
        if node_id in seen or node_id not in nodes:
            continue
        seen.add(node_id)
        data = nodes[node_id].get("data")
        if isinstance(data, Mapping):
            yield {k: v for k, v in data.items() if k not in _NODE_META}
        reading.extend(edges.get(node_id, []))


# Reading the database


def _queries(schema: str) -> dict[str, str]:
    if not _SCHEMA_NAME.fullmatch(schema):
        raise ValueError(f"Not a schema name: {schema!r}")
    s = schema
    return {
        "layer": f"SELECT name, properties, other_properties FROM {s}.layer WHERE id = $1",
        "layer_styles": f"SELECT document FROM {s}.layer_style WHERE layer_id = $1",
        "layer_projects": f"""
            SELECT lp.id, lp.name, lp.properties, lp.other_properties, lp.query,
                   lp.charts, p.id AS project_id, p.name AS project_name,
                   p.deleted_at IS NOT NULL AS trashed
            FROM {s}.layer_project lp
            JOIN {s}.project p ON p.id = lp.project_id
            WHERE lp.layer_id = $1
        """,
        "project_styles": f"""
            SELECT layer_project_id, document FROM {s}.layer_style
            WHERE layer_project_id = ANY($1::integer[])
        """,
        "dashboards": f"""
            SELECT id, name, deleted_at IS NOT NULL AS trashed, builder_config
            FROM {s}.project
            WHERE id = ANY($1::uuid[]) AND builder_config IS NOT NULL
        """,
        "reports": f"""
            SELECT r.name, r.config, p.id AS project_id, p.name AS project_name,
                   p.deleted_at IS NOT NULL AS trashed
            FROM {s}.report_layout r
            JOIN {s}.project p ON p.id = r.project_id
            WHERE r.project_id = ANY($1::uuid[])
        """,
        # A workflow of any project can read the layer by its id.
        "workflows": f"""
            SELECT w.id, w.name, w.config, p.id AS project_id,
                   p.name AS project_name, p.deleted_at IS NOT NULL AS trashed
            FROM {s}.workflow w
            JOIN {s}.project p ON p.id = w.project_id
            WHERE jsonb_path_exists(
                w.config, '$.nodes[*].data ? (@.layerId == $id)',
                jsonb_build_object('id', $1::text)
            )
            OR jsonb_path_exists(
                w.config, '$.nodes[*].data.projectLayerId ? (@ == $ids[*])',
                jsonb_build_object('ids', to_jsonb($2::integer[]))
            )
        """,
    }


def _in_project(name: str | None, trashed: bool) -> str:
    return f"in project {name}" + (" (in trash)" if trashed else "")


_WHAT = {"style": "Style", "labels": "Labels", "popup": "Popup"}


async def columns_in_use(
    conn: Any, schema: str, layer_id: UUID, columns: Collection[str]
) -> dict[str, list[ColumnPlace]]:
    """For each column of ``columns`` that something names, the places that
    name it (see the module docstring for what is read). Columns nothing
    names are left out; an unknown layer names nothing."""
    wanted = set(columns)
    if not wanted:
        return {}
    sql = _queries(schema)
    layer = await conn.fetchrow(sql["layer"], layer_id)
    if layer is None:
        return {}
    found: dict[str, set[ColumnPlace]] = {}

    def record(
        kind: PlaceKind,
        document: Any,
        label: str,
        project_id: UUID | None = None,
        project_name: str | None = None,
        workflow_id: UUID | None = None,
    ) -> None:
        names = field_names_in(document, wanted)
        if not names:
            return
        place = ColumnPlace(
            kind=kind,
            project_id=project_id,
            project_name=project_name,
            workflow_id=workflow_id,
            label=label,
        )
        for name in names:
            found.setdefault(name, set()).add(place)

    # The dataset's own style and table settings.
    of_layer = f"of {layer['name']} (the dataset)"
    documents = [_json(layer["properties"])] + [
        _json(row["document"])
        for row in await conn.fetch(sql["layer_styles"], layer_id)
    ]
    for document in documents:
        for kind, part in _style_parts(document):
            record(kind, part, f"{_WHAT[kind]} {of_layer}")
    record("table", _json(layer["other_properties"]), f"Table {of_layer}")

    # Every project layer of it.
    lps = await conn.fetch(sql["layer_projects"], layer_id)
    ids = [row["id"] for row in lps]
    styles: dict[int, list[Any]] = {}
    if ids:
        for row in await conn.fetch(sql["project_styles"], ids):
            styles.setdefault(row["layer_project_id"], []).append(
                _json(row["document"])
            )
    projects = {row["project_id"] for row in lps}
    for row in lps:
        where = f"of {row['name']} {_in_project(row['project_name'], row['trashed'])}"
        project = {"project_id": row["project_id"], "project_name": row["project_name"]}
        for document in [_json(row["properties"]), *styles.get(row["id"], [])]:
            for kind, part in _style_parts(document):
                record(kind, part, f"{_WHAT[kind]} {where}", **project)
        record("filter", _json(row["query"]), f"Filter {where}", **project)
        record("table", _json(row["other_properties"]), f"Table {where}", **project)
        record("widget", _json(row["charts"]), f"Chart {where}", **project)

    if projects:
        project_ids = list(projects)
        for row in await conn.fetch(sql["dashboards"], project_ids):
            project = {"project_id": row["id"], "project_name": row["name"]}
            dashboard = f"the dashboard of project {row['name']}" + (
                " (in trash)" if row["trashed"] else ""
            )
            for kind, label, part in _dashboard_parts(
                _json(row["builder_config"]), ids, dashboard
            ):
                record(kind, part, label, **project)
        for row in await conn.fetch(sql["reports"], project_ids):
            record(
                "report",
                list(_report_parts(_json(row["config"]), ids)),
                f"Report {row['name']} {_in_project(row['project_name'], row['trashed'])}",
                project_id=row["project_id"],
                project_name=row["project_name"],
            )

    for row in await conn.fetch(sql["workflows"], str(layer_id), ids):
        record(
            "workflow",
            list(_workflow_parts(_json(row["config"]), layer_id, ids)),
            f"Workflow {row['name']} {_in_project(row['project_name'], row['trashed'])}",
            project_id=row["project_id"],
            project_name=row["project_name"],
            workflow_id=row["id"],
        )

    return {
        name: sorted(
            places,
            key=lambda p: (
                _KIND_ORDER[p.kind],
                p.project_name is not None,
                p.project_name or "",
                p.label,
            ),
        )
        for name, places in sorted(found.items())
    }
