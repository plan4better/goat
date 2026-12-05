"""Where a layer's columns are used (connectors phase 2 spec 12.6, P8).

A refresh that would drop a column holds when something still names it; the
Review dialog lists those places and offers a replacement where the reference
is a plain field reference. core's Review route and the refresh job both call
:func:`columns_in_use`, so the two always agree.

The check is conservative: a column counts as used when its name occurs in a
document that belongs to the layer, as a JSON string value, as an object key,
as a placeholder of a template string (``{name}`` in a label, ``{{ name }}``
and ``{% if name > 1 %}`` in popup HTML, ``{feature.name}`` and
``{{@feature.name}}`` in a report), or as an identifier in one of the free
SQL texts listed below. A false positive asks a person; a direct field
reference is never missed. A column named like a structural key of these
documents (``type``, ``name``) therefore counts as used wherever such a key
occurs.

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
- ``widget``: dashboard widgets in ``project.builder_config`` bound to one of
  the layer's project layers (``setup.layer_project_id``, or any nested
  ``layer_project_id`` such as a rich text variable's), the dashboard search
  (``settings.search.layers``) and ``layer_project.charts``.
- ``project_filter``: dashboard filter widgets (``config.type`` ``filter``)
  on one of the layer's project layers, or targeting one through
  ``options.target_layers``; only the targeting entry is read then.
- ``report``: ``report_layout.config`` elements bound to one of the layer's
  project layers (a nested ``layer_project_id``, a map's ``map_config.layers``,
  ``config.locked_layer_ids`` or the keys of ``config.locked_layer_styles``),
  and the atlas when its coverage is one. With such an atlas, the
  ``feature.<name>`` placeholders of every element count too (text elements
  print the page's feature). A map's locked style of the layer
  (``config.locked_layer_styles[<id>]``) is split like any style document
  into ``style``, ``labels`` and ``popup`` places named after the report;
  the locked basemap (``config.locked_basemap_url``) is not read.
- ``workflow``: ``workflow.config`` nodes reading the layer (``data.layerId``,
  ``data.projectLayerId`` one of its project layers, or an entry of
  ``data.config.additional_layers``), their settings, and every node
  downstream of them along the edges (their columns reach those nodes).

Free SQL texts, matched as identifiers (``betreiber``, ``t.betreiber``,
``"betreiber"``), and only in these keys: a custom If node's
``customExpression`` (``mode`` ``custom``), a ``custom_sql`` node's
``config.sql_query``, a dashboard table widget's ``setup.sql_query``
(``query_mode`` ``sql``) and an ``operation_value`` whose ``operation_type``
is ``expression``.

Published snapshots: a ``project_public.config`` naming the layer in
``layers[*].layer_id`` is read with the snapshot's own project layers (their
properties, query, other properties and charts, ``styles[<id>][*].document``
and ``project.builder_config``). Those places carry ``published`` and are
never replaceable: a snapshot changes by publishing again. The refresh job
reads them with the column SELECT on ``project_public (project_id, config)``
that core's ``goat_job_grants()`` gives tools jobs (never the password); a
login without it (grants from before) skips the snapshots instead of failing.

Inside a widget, report element or atlas, a part bound to another layer's
project layer (an other ``layer_project_id``) is not read. Projects in the
trash and hidden template copies count, and their labels say so: either can
come back.

Standard library and ``goatlib.style.data_check`` (which core already loads)
only: core imports this on its slim image. The caller passes an asyncpg
connection, or anything with its ``fetch``, ``fetchrow`` and ``fetchval``
taking ``$n`` parameters (core an adapter over its SQLAlchemy connection),
and the schema (core's ``customer``; tests a scratch one).

:func:`rewrite_fields` is the other way round: the Review dialog's
replacements, applied only where the style checker reads a field.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any, Literal, get_args
from uuid import UUID

from goatlib.style.data_check import _LIQUID_OUT, _LIQUID_TAG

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
#: A Liquid block, `{{ ... }}` or `{% ... %}`, whose body names fields.
_LIQUID_BLOCK = re.compile(r"\{\{(.*?)\}\}|\{%(.*?)%\}", re.DOTALL)
#: A report's feature placeholder: `{feature.name}`, `{{@feature.name}}`.
_FEATURE = re.compile(r"\{+\s*@?feature\.([^{}|]+?)\s*\}+")
#: What a locked report map keeps of other things than its own settings: every
#: locked layer's style (the layer's own is read on its own) and the basemap,
#: possibly a whole MapLibre style whose keys and values name no column.
_LOCKED_SNAPSHOT = frozenset({"locked_layer_styles", "locked_basemap_url"})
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
    #: In a published snapshot of the project (``project_public``).
    published: bool = False


def replaceable(place: ColumnPlace) -> bool:
    """Whether the Review dialog offers a replacement column for the place
    (labels, popup, style, filter of the live project); any other place, and
    every place in a published snapshot, gets a link only."""
    return place.kind in _REPLACEABLE and not place.published


# Matching


def _placeholder_names(text: str) -> Iterator[str]:
    for match in _PLACEHOLDER.finditer(text):
        name = match.group(1).split("|", 1)[0].strip().lstrip("@")
        yield name
        if name.startswith("feature."):
            yield name[len("feature.") :]
    if "{{" in text or "{%" in text:
        yield from (m.group(1) for m in _LIQUID_OUT.finditer(text))
        yield from (m.group(2) for m in _LIQUID_TAG.finditer(text))


def _identifier_in(text: str, column: str) -> bool:
    """Whether ``text`` (SQL, a Liquid block) names ``column`` as an
    identifier: on its own, after a ``.``, or double-quoted."""
    if f'"{column}"' in text:
        return True
    return re.search(rf"(?<![\w\"]){re.escape(column)}(?![\w\"])", text) is not None


def field_names_in(document: Any, columns: Collection[str]) -> set[str]:
    """Every column of ``columns`` whose name occurs in ``document``: as a JSON
    string value, as an object key, or as a template placeholder in a string
    (any identifier inside a Liquid block counts)."""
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
                for match in _LIQUID_BLOCK.finditer(node):
                    body = match.group(1) or match.group(2) or ""
                    found.update(c for c in wanted if _identifier_in(body, c))
        elif isinstance(node, Mapping):
            for key, value in node.items():
                if isinstance(key, str) and key in wanted:
                    found.add(key)
                stack.append(value)
        elif isinstance(node, (list, tuple)):
            stack.extend(node)
    return found


def _get(node: Any, *path: str) -> Any:
    for key in path:
        node = node.get(key) if isinstance(node, Mapping) else None
    return node


def _expressions(document: Any) -> Iterator[str]:
    """The free SQL texts in ``document``, from the four keys that hold one."""
    stack = [document]
    while stack:
        node = stack.pop()
        if isinstance(node, Mapping):
            texts = [
                node.get("customExpression")
                if node.get("type") == "if" and node.get("mode") == "custom"
                else None,
                _get(node, "config", "sql_query")
                if node.get("processId") == "custom_sql"
                else None,
                _get(node, "setup", "sql_query")
                if node.get("type") == "table"
                and _get(node, "setup", "query_mode") == "sql"
                else None,
                node.get("operation_value")
                if node.get("operation_type") == "expression"
                else None,
            ]
            yield from (t for t in texts if isinstance(t, str))
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)


def _matches(document: Any, wanted: set[str], texts: Iterable[str]) -> set[str]:
    found = field_names_in(document, wanted)
    for text in texts:
        found.update(c for c in wanted - found if _identifier_in(text, c))
    return found


def _feature_fields(node: Any) -> list[str]:
    """The ``feature.<name>`` placeholders in every string of ``node``."""
    names: set[str] = set()
    stack = [node]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            names.update(m.group(1) for m in _FEATURE.finditer(item))
        elif isinstance(item, Mapping):
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return sorted(names)


# Rewriting: the Review dialog's replacements

#: Keys whose string value is a field the style reads: value forms,
#: classifications, order, time, a label's priority, popup attributes and
#: blocks, the legacy ``text_label`` (``field``), and CQL2-JSON (``property``).
_FIELD_KEYS = frozenset({"field", "property"})
#: Keys whose string value is a template that names fields: a label's text, a
#: popup's or block's HTML, an image block's address.
_TEMPLATE_KEYS = frozenset({"text", "html", "url_template"})
#: CQL2 operators that combine conditions: what is left of them after one of
#: their conditions goes.
_LOGICAL = frozenset({"and", "or"})
#: Keys whose loss takes their object with it: a rule without its condition
#: would apply to every feature.
_HOLDS = frozenset({"when"})
#: Lists that mean nothing with an item less: a value by zoom whose stops
#: lose one goes as a whole.
_WHOLE_LISTS = frozenset({"zoom"})
_GONE: Any = object()


def _legacy_holder(parent_key: str | None) -> bool:
    """Whether an object under ``parent_key`` names its field by ``name``: a
    pre-GOAT-Style ``<part>_field`` or an ``attributes`` entry of a legacy
    popup (``interaction``)."""
    return parent_key is not None and (
        parent_key.endswith("_field") or parent_key == "attributes"
    )


def _identifiers(columns: Collection[str]) -> re.Pattern[str]:
    """The columns as identifiers (the rule of :func:`_identifier_in`, a
    quoted string left out), longest first."""
    names = "|".join(re.escape(c) for c in sorted(columns, key=len, reverse=True))
    return re.compile(rf"(?<![\w\"])({names})(?![\w\"])")


def _template_reads(text: str, columns: re.Pattern[str]) -> bool:
    return any(
        columns.search(m.group(0)) is not None for m in _PLACEHOLDER.finditer(text)
    )


def _renamed_template(text: str, renames: Mapping[str, str]) -> str:
    """``text`` with the placeholders and Liquid blocks naming a renamed
    column naming its replacement; the text around them is left alone."""
    if not renames:
        return text
    columns = _identifiers(renames)
    return _PLACEHOLDER.sub(
        lambda block: columns.sub(lambda m: renames[m.group(1)], block.group(0)),
        text,
    )


def _rename(node: Any, renames: Mapping[str, str], parent_key: str | None) -> Any:
    if isinstance(node, Mapping):
        legacy = _legacy_holder(parent_key)
        out: dict[Any, Any] = {}
        for key, value in node.items():
            reads = key in _FIELD_KEYS or (legacy and key == "name")
            if reads and isinstance(value, str) and value in renames:
                out[key] = renames[value]
            elif key in _TEMPLATE_KEYS and isinstance(value, str):
                out[key] = _renamed_template(value, renames)
            else:
                out[key] = _rename(value, renames, key)
        return out
    if isinstance(node, list):
        return [_rename(item, renames, parent_key) for item in node]
    return node


def _reads(
    node: Mapping[Any, Any],
    offs: Collection[str],
    columns: re.Pattern[str],
    parent_key: str | None,
) -> bool:
    """Whether the object itself reads one of ``offs``, at one of its own keys."""
    legacy = _legacy_holder(parent_key)
    for key, value in node.items():
        if not isinstance(value, str):
            continue
        if (key in _FIELD_KEYS or (legacy and key == "name")) and value in offs:
            return True
        if key in _TEMPLATE_KEYS and _template_reads(value, columns):
            return True
    return False


def _off(
    node: Any, offs: Collection[str], columns: re.Pattern[str], parent_key: str | None
) -> Any:
    """``node`` without the uses of ``offs``, or ``_GONE`` when it is one."""
    if isinstance(node, Mapping):
        if _reads(node, offs, columns, parent_key):
            return _GONE
        out: dict[Any, Any] = {}
        for key, value in node.items():
            kept = _off(value, offs, columns, key)
            if kept is _GONE:
                if key in _HOLDS:
                    return _GONE
                continue
            if (
                key in _WHOLE_LISTS
                and isinstance(value, list)
                and len(kept) < len(value)
            ):
                return _GONE
            out[key] = kept
        args = node.get("args")
        if "op" in node and isinstance(args, list) and len(out["args"]) < len(args):
            # A CQL2 condition lost an argument.
            if node["op"] not in _LOGICAL or not out["args"]:
                return _GONE
            if len(out["args"]) == 1:
                return out["args"][0]
        return out
    if isinstance(node, list):
        items = []
        for item in node:
            kept = _off(item, offs, columns, parent_key)
            if kept is _GONE:
                continue
            if isinstance(item, list) and len(kept) < len(item):
                # A pair (a zoom stop) without one of its halves is none.
                continue
            items.append(kept)
        return items
    return node


def rewrite_fields(document: Any, replacements: Mapping[str, str | None]) -> Any:
    """``document`` (a style, legacy properties, a CQL2-JSON filter) with the
    fields of ``replacements`` replaced where the document reads them, as a
    new document; ``document`` is not changed.

    A field is replaced where the style checker reads it
    (``goatlib.style.data_check``): at a ``field`` or ``property`` key, in the
    placeholders and Liquid blocks of a label's text, a popup's HTML and an
    image's address, and by ``name`` in a legacy ``<part>_field`` or popup
    attribute. A value, a class name or a style name spelled like the column
    stays.

    A replacement of None turns each use off: the label, popup attribute,
    popup block, classification, value form, order or time that reads the
    field goes (a popup whose HTML shows it, the popup), so the part falls
    back to its default; a filter condition goes, an ``and`` or ``or`` left
    with one condition becomes it, and a style rule whose condition goes
    goes with it. A document that is only such a use (a filter of one
    condition) becomes None. Uses turned off go first, then renames.
    """
    offs = {old for old, new in replacements.items() if new is None}
    renames = {old: new for old, new in replacements.items() if new is not None}
    result = _rename(document, {}, None)
    if offs:
        result = _off(result, offs, _identifiers(offs), None)
        if result is _GONE:
            return None
    if renames:
        result = _rename(result, renames, None)
    return result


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


def _foreign(node: Any, ids: Collection[int]) -> bool:
    lp = _lp_id(node)
    return lp is not None and lp not in ids


def _own(node: Any, ids: Collection[int]) -> Any:
    """``node`` without the objects inside it bound to another project layer."""
    if isinstance(node, Mapping):
        return {
            key: _own(value, ids)
            for key, value in node.items()
            if not _foreign(value, ids)
        }
    if isinstance(node, list):
        return [_own(item, ids) for item in node if not _foreign(item, ids)]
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
            targets = _get(cfg, "options", "target_layers")
            mine = [t for t in targets or [] if _lp_id(t) in ids]
            if mine:
                yield "project_filter", label, mine
        elif _binds(cfg, ids):
            yield kind, label, _own(cfg, ids)
    layers = _get(config, "settings", "search", "layers")
    mine = [entry for entry in layers or [] if _lp_id(entry) in ids]
    if mine:
        yield "widget", f"Search of {dashboard}", mine


def _int_ids(values: Any) -> set[int]:
    """Project layer ids from a list of ids or of their string forms."""
    found: set[int] = set()
    for value in values or []:
        if isinstance(value, int) and not isinstance(value, bool):
            found.add(value)
        elif isinstance(value, str) and value.isdigit():
            found.add(int(value))
    return found


def _report_parts(
    config: Any, ids: Collection[int]
) -> tuple[list[Any], list[tuple[int, Any]]]:
    """The parts of a report layout bound to one of ``ids``, and the locked
    style documents of those project layers in its maps, as ``(id, document)``."""
    parts: list[Any] = []
    locked: list[tuple[int, Any]] = []
    if not isinstance(config, Mapping):
        return parts, locked
    elements = [e for e in config.get("elements") or [] if isinstance(e, Mapping)]
    atlas = config.get("atlas")
    if isinstance(atlas, Mapping) and _lp_id(atlas.get("coverage")) in ids:
        parts.append(atlas)
        parts.append(_feature_fields(elements))
    for element in elements:
        element_config = element.get("config")
        styles = _get(element, "config", "locked_layer_styles")
        styles = styles if isinstance(styles, Mapping) else {}
        mapped = (
            _int_ids(_get(element, "map_config", "layers"))
            | _int_ids(_get(element, "config", "locked_layer_ids"))
            | _int_ids(styles.keys())
        )
        if not (_binds(element, ids) or mapped & set(ids)):
            continue
        if isinstance(element_config, Mapping):
            element = {
                **element,
                "config": {
                    k: v for k, v in element_config.items() if k not in _LOCKED_SNAPSHOT
                },
            }
        parts.append(_own(element, ids))
        locked.extend((i, styles[str(i)]) for i in ids if str(i) in styles)
    return parts, locked


def _reads_layer(data: Mapping[str, Any], layer_id: UUID, ids: Collection[int]) -> bool:
    lp = data.get("projectLayerId")
    additional = _get(data, "config", "additional_layers")
    return (
        data.get("layerId") == str(layer_id)
        or (isinstance(lp, int) and lp in ids)
        or any(
            _get(entry, "layerId") == str(layer_id)
            for entry in (additional if isinstance(additional, list) else [])
        )
    )


def _workflow_parts(
    config: Any, layer_id: UUID, ids: Collection[int]
) -> list[Mapping[str, Any]]:
    """The data of the workflow nodes reading the layer and of every node
    downstream of them."""
    if not isinstance(config, Mapping):
        return []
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
        and _reads_layer(data, layer_id, ids)
    ]
    seen: set[Any] = set()
    found: list[Mapping[str, Any]] = []
    while reading:
        node_id = reading.pop()
        if node_id in seen or node_id not in nodes:
            continue
        seen.add(node_id)
        data = nodes[node_id].get("data")
        if isinstance(data, Mapping):
            found.append(data)
        reading.extend(edges.get(node_id, []))
    return found


# Reading the database


def _queries(schema: str) -> dict[str, str]:
    if not _SCHEMA_NAME.fullmatch(schema):
        raise ValueError(f"Not a schema name: {schema!r}")
    s = schema
    project = """p.id AS project_id, p.name AS project_name,
        p.deleted_at IS NOT NULL AS trashed, p.is_template_source AS template"""
    return {
        "layer": f"SELECT name, properties, other_properties FROM {s}.layer WHERE id = $1",
        "layer_styles": f"SELECT document FROM {s}.layer_style WHERE layer_id = $1",
        "layer_projects": f"""
            SELECT lp.id, lp.name, lp.properties, lp.other_properties, lp.query,
                   lp.charts, {project}
            FROM {s}.layer_project lp
            JOIN {s}.project p ON p.id = lp.project_id
            WHERE lp.layer_id = $1
        """,
        "project_styles": f"""
            SELECT layer_project_id, document FROM {s}.layer_style
            WHERE layer_project_id = ANY($1::integer[])
        """,
        "dashboards": f"""
            SELECT p.builder_config, {project}
            FROM {s}.project p
            WHERE p.id = ANY($1::uuid[]) AND p.builder_config IS NOT NULL
        """,
        "reports": f"""
            SELECT r.name, r.config, {project}
            FROM {s}.report_layout r
            JOIN {s}.project p ON p.id = r.project_id
            WHERE r.project_id = ANY($1::uuid[])
        """,
        # A workflow of any project can read the layer by its id.
        "workflows": f"""
            SELECT w.id, w.name, w.config, {project}
            FROM {s}.workflow w
            JOIN {s}.project p ON p.id = w.project_id
            WHERE jsonb_path_exists(
                w.config,
                '$.nodes[*].data ? (@.layerId == $id
                    || @.config.additional_layers[*].layerId == $id)',
                jsonb_build_object('id', $1::text)
            )
            OR jsonb_path_exists(
                w.config, '$.nodes[*].data.projectLayerId ? (@ == $ids[*])',
                jsonb_build_object('ids', to_jsonb($2::integer[]))
            )
        """,
        "snapshots_readable": f"""
            SELECT to_regclass('{s}.project_public') IS NOT NULL
               AND has_column_privilege('{s}.project_public', 'config', 'SELECT')
               AND has_column_privilege('{s}.project_public', 'project_id', 'SELECT')
        """,
        "snapshots": f"""
            SELECT pp.config, {project}
            FROM {s}.project_public pp
            JOIN {s}.project p ON p.id = pp.project_id
            WHERE jsonb_path_exists(
                pp.config, '$.layers[*] ? (@.layer_id == $id)',
                jsonb_build_object('id', $1::text)
            )
        """,
    }


def _project(row: Mapping[str, Any], published: bool = False) -> str:
    """``project X``, with what the project is: published, in the trash, a
    template copy."""
    marks = [
        mark
        for mark, on in (
            ("published", published),
            ("in trash", row["trashed"]),
            ("template copy", row["template"]),
        )
        if on
    ]
    return f"project {row['project_name']}" + (
        f" ({', '.join(marks)})" if marks else ""
    )


def _in_project(row: Mapping[str, Any], published: bool = False) -> str:
    return f"in {_project(row, published)}"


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
        row: Mapping[str, Any] | None = None,
        *,
        workflow_id: UUID | None = None,
        published: bool = False,
    ) -> None:
        names = _matches(document, wanted, _expressions(document))
        if not names:
            return
        place = ColumnPlace(
            kind=kind,
            project_id=row["project_id"] if row else None,
            project_name=row["project_name"] if row else None,
            workflow_id=workflow_id,
            label=label,
            published=published,
        )
        for name in names:
            found.setdefault(name, set()).add(place)

    def record_layer_project(
        entry: Mapping[str, Any],
        documents: list[Any],
        row: Mapping[str, Any],
        published: bool = False,
    ) -> None:
        """A project layer (live, or as a snapshot holds it) and its styles."""
        where = f"of {entry.get('name')} {_in_project(row, published)}"
        for document in [_json(entry.get("properties")), *documents]:
            for kind, part in _style_parts(document):
                record(kind, part, f"{_WHAT[kind]} {where}", row, published=published)
        for kind, key, what in (
            ("filter", "query", "Filter"),
            ("table", "other_properties", "Table"),
            ("widget", "charts", "Chart"),
        ):
            record(
                kind, _json(entry.get(key)), f"{what} {where}", row, published=published
            )

    def record_dashboard(
        config: Any, ids: list[int], row: Mapping[str, Any], published: bool = False
    ) -> None:
        dashboard = f"the dashboard of {_project(row, published)}"
        for kind, label, part in _dashboard_parts(config, ids, dashboard):
            record(kind, part, label, row, published=published)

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
    names = {row["id"]: row["name"] for row in lps}
    styles: dict[int, list[Any]] = {}
    if ids:
        for row in await conn.fetch(sql["project_styles"], ids):
            styles.setdefault(row["layer_project_id"], []).append(
                _json(row["document"])
            )
    for row in lps:
        record_layer_project(row, styles.get(row["id"], []), row)

    project_ids = list({row["project_id"] for row in lps})
    if project_ids:
        for row in await conn.fetch(sql["dashboards"], project_ids):
            record_dashboard(_json(row["builder_config"]), ids, row)
        for row in await conn.fetch(sql["reports"], project_ids):
            where = _in_project(row)
            parts, locked = _report_parts(_json(row["config"]), ids)
            record("report", parts, f"Report {row['name']} {where}", row)
            for lp, document in locked:
                for kind, part in _style_parts(_json(document)):
                    record(
                        kind,
                        part,
                        f"{_WHAT[kind]} of {names[lp]} locked in report "
                        f"{row['name']} {where}",
                        row,
                    )

    for row in await conn.fetch(sql["workflows"], str(layer_id), ids):
        data = _workflow_parts(_json(row["config"]), layer_id, ids)
        names_found = _matches(
            [{k: v for k, v in d.items() if k not in _NODE_META} for d in data],
            wanted,
            _expressions(data),
        )
        record(
            "workflow",
            sorted(names_found),
            f"Workflow {row['name']} {_in_project(row)}",
            row,
            workflow_id=row["id"],
        )

    # Published snapshots, with the project layers they froze.
    if await conn.fetchval(sql["snapshots_readable"]):
        for row in await conn.fetch(sql["snapshots"], str(layer_id)):
            config = _json(row["config"])
            entries = [
                entry
                for entry in _get(config, "layers") or []
                if _get(entry, "layer_id") == str(layer_id)
                and isinstance(_get(entry, "id"), int)
            ]
            snapshot_ids = [entry["id"] for entry in entries]
            frozen = _get(config, "styles") or {}
            for entry in entries:
                kept = (
                    frozen.get(str(entry["id"])) if isinstance(frozen, Mapping) else []
                )
                record_layer_project(
                    entry,
                    [_get(style, "document") for style in kept or []],
                    row,
                    published=True,
                )
            record_dashboard(
                _get(config, "project", "builder_config"),
                snapshot_ids,
                row,
                published=True,
            )

    return {
        name: sorted(
            places,
            key=lambda p: (
                _KIND_ORDER[p.kind],
                p.published,
                p.project_name is not None,
                p.project_name or "",
                p.label,
            ),
        )
        for name, places in sorted(found.items())
    }
