"""Columns in use against Postgres: styles, filters, dashboards, reports and
workflows that name a layer's columns.

Runs on a throwaway schema in the ``goat_unittest`` database, dropped at the
end, with the columns of ``layer``, ``project``, ``layer_project``,
``layer_style``, ``workflow`` and ``report_layout`` the module reads. Run with
the repository's ``.env`` in the environment:
    set -a; . ../../../.env; set +a
    uv run --no-sync pytest tests/integration/connections/test_columns_in_use_sql.py -m integration -v
"""

from __future__ import annotations

import json
import os
import socket
import uuid
from collections.abc import AsyncIterator
from typing import Any

import asyncpg
import pytest
from goatlib.config.postgres import asyncpg_connect_args, transaction_pooler_enabled
from goatlib.connections.columns_in_use import (
    ColumnPlace,
    columns_in_use,
    replaceable,
)

DATABASE = "goat_unittest"
SCHEMA = f"columns_in_use_test_{os.getpid()}"
HOST = os.getenv("POSTGRES_SERVER", "localhost")
PORT = int(os.getenv("POSTGRES_PORT", "5432"))


def _database_reachable() -> bool:
    try:
        socket.create_connection((HOST, PORT), timeout=2).close()
    except OSError:
        return False
    return True


pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio(loop_scope="session"),
    pytest.mark.skipif(
        not _database_reachable(), reason=f"no database at {HOST}:{PORT}"
    ),
]

_DDL = f"""
CREATE SCHEMA {SCHEMA};
CREATE TABLE {SCHEMA}.layer (
    id uuid PRIMARY KEY,
    name text NOT NULL,
    properties jsonb,
    other_properties jsonb
);
CREATE TABLE {SCHEMA}.project (
    id uuid PRIMARY KEY,
    name text NOT NULL,
    builder_config jsonb,
    deleted_at timestamptz,
    is_template_source boolean NOT NULL DEFAULT false
);
CREATE TABLE {SCHEMA}.project_public (
    project_id uuid PRIMARY KEY REFERENCES {SCHEMA}.project (id) ON DELETE CASCADE,
    password text,
    config jsonb NOT NULL
);
CREATE TABLE {SCHEMA}.layer_project (
    id serial PRIMARY KEY,
    layer_id uuid REFERENCES {SCHEMA}.layer (id) ON DELETE CASCADE,
    project_id uuid REFERENCES {SCHEMA}.project (id) ON DELETE CASCADE,
    name text NOT NULL,
    properties jsonb,
    other_properties jsonb,
    query jsonb,
    charts jsonb
);
CREATE TABLE {SCHEMA}.layer_style (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    layer_project_id integer REFERENCES {SCHEMA}.layer_project (id) ON DELETE CASCADE,
    layer_id uuid REFERENCES {SCHEMA}.layer (id) ON DELETE CASCADE,
    name text NOT NULL,
    document jsonb NOT NULL
);
CREATE TABLE {SCHEMA}.workflow (
    id uuid PRIMARY KEY,
    project_id uuid NOT NULL REFERENCES {SCHEMA}.project (id) ON DELETE CASCADE,
    name text NOT NULL,
    config jsonb NOT NULL
);
CREATE TABLE {SCHEMA}.report_layout (
    id uuid PRIMARY KEY,
    project_id uuid NOT NULL REFERENCES {SCHEMA}.project (id) ON DELETE CASCADE,
    name text NOT NULL,
    config jsonb NOT NULL
);
"""


async def connect() -> asyncpg.Connection:
    return await asyncpg.connect(
        host=HOST,
        port=PORT,
        user=os.getenv("POSTGRES_USER", "postgres"),
        password=os.getenv("POSTGRES_PASSWORD", "postgres"),
        database=DATABASE,
        timeout=5,
        **asyncpg_connect_args(
            "goat-columns-in-use-test", transaction_pooler_enabled()
        ),
    )


@pytest.fixture
async def pg() -> AsyncIterator[asyncpg.Connection]:
    try:
        conn = await connect()
    except (OSError, asyncpg.PostgresError) as error:
        pytest.skip(f"PostgreSQL not reachable: {error}")
    await conn.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
    await conn.execute(_DDL)
    try:
        yield conn
    finally:
        await conn.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")
        await conn.close()


def _j(value: Any) -> str | None:
    return None if value is None else json.dumps(value)


async def add_layer(
    pg: asyncpg.Connection,
    name: str = "Spielplätze",
    properties: Any = None,
    other_properties: Any = None,
) -> uuid.UUID:
    layer = uuid.uuid4()
    await pg.execute(
        f"INSERT INTO {SCHEMA}.layer (id, name, properties, other_properties) "
        "VALUES ($1, $2, $3::jsonb, $4::jsonb)",
        layer,
        name,
        _j(properties),
        _j(other_properties),
    )
    return layer


async def add_project(
    pg: asyncpg.Connection,
    name: str,
    builder_config: Any = None,
    trashed: bool = False,
    template: bool = False,
) -> uuid.UUID:
    project = uuid.uuid4()
    await pg.execute(
        f"INSERT INTO {SCHEMA}.project "
        "(id, name, builder_config, deleted_at, is_template_source) "
        "VALUES ($1, $2, $3::jsonb, CASE WHEN $4 THEN now() END, $5)",
        project,
        name,
        _j(builder_config),
        trashed,
        template,
    )
    return project


async def add_layer_project(
    pg: asyncpg.Connection,
    layer: uuid.UUID,
    project: uuid.UUID,
    name: str = "Spielplätze",
    *,
    style: Any = None,
    properties: Any = None,
    other_properties: Any = None,
    query: Any = None,
    charts: Any = None,
) -> int:
    lp = await pg.fetchval(
        f"INSERT INTO {SCHEMA}.layer_project "
        "(layer_id, project_id, name, properties, other_properties, query, charts) "
        "VALUES ($1, $2, $3, $4::jsonb, $5::jsonb, $6::jsonb, $7::jsonb) RETURNING id",
        layer,
        project,
        name,
        _j(properties),
        _j(other_properties),
        _j(query),
        _j(charts),
    )
    if style is not None:
        await pg.execute(
            f"INSERT INTO {SCHEMA}.layer_style (layer_project_id, name, document) "
            "VALUES ($1, 'Style 1', $2::jsonb)",
            lp,
            _j(style),
        )
    return lp


async def add_workflow(
    pg: asyncpg.Connection, project: uuid.UUID, name: str, config: Any
) -> uuid.UUID:
    workflow = uuid.uuid4()
    await pg.execute(
        f"INSERT INTO {SCHEMA}.workflow (id, project_id, name, config) "
        "VALUES ($1, $2, $3, $4::jsonb)",
        workflow,
        project,
        name,
        _j(config),
    )
    return workflow


def _filter(attribute: str, value: Any) -> dict[str, Any]:
    """A dataset step's filter as the workflow stores it (not CQL)."""
    return {
        "op": "and",
        "expressions": [
            {
                "id": "e1",
                "type": "logical",
                "attribute": attribute,
                "expression": "is",
                "value": value,
            }
        ],
    }


def _style(**symbol: Any) -> dict[str, Any]:
    return {"version": "1.0.0", "kind": "vector", "symbol": symbol}


def _dashboard(*widgets: dict[str, Any], search: Any = None) -> dict[str, Any]:
    config: dict[str, Any] = {
        "settings": {},
        "interface": [
            {
                "id": "panel-1",
                "type": "panel",
                "position": "left",
                "widgets": [
                    {"id": f"w{i}", "type": "widget", "config": w}
                    for i, w in enumerate(widgets)
                ],
            }
        ],
    }
    if search is not None:
        config["settings"]["search"] = {"places": True, "layers": search}
    return config


async def test_places_across_projects(pg: asyncpg.Connection) -> None:
    layer = await add_layer(pg)
    gruen = await add_project(pg, "Grünflächenplan")
    other = await add_project(pg, "Spielplatzbedarf")
    await add_layer_project(
        pg,
        layer,
        gruen,
        style=_style(
            fill={"color": "#00aa00"}, label={"text": "{betreiber}", "size": 12}
        ),
    )
    await add_layer_project(pg, layer, other, style=_style(fill={"color": "#ff0000"}))
    workflow = await add_workflow(
        pg,
        other,
        "Analyse",
        {
            "nodes": [
                {
                    "id": "n1",
                    "type": "dataset",
                    "data": {
                        "type": "dataset",
                        "label": "Spielplätze",
                        "layerId": str(layer),
                        "filter": _filter("betreiber", "Stadt"),
                    },
                }
            ],
            "edges": [],
        },
    )

    found = await columns_in_use(pg, SCHEMA, layer, ["betreiber", "name"])

    assert found == {
        "betreiber": [
            ColumnPlace(
                kind="labels",
                project_id=gruen,
                project_name="Grünflächenplan",
                workflow_id=None,
                label="Labels of Spielplätze in project Grünflächenplan",
            ),
            ColumnPlace(
                kind="workflow",
                project_id=other,
                project_name="Spielplatzbedarf",
                workflow_id=workflow,
                label="Workflow Analyse in project Spielplatzbedarf",
            ),
        ]
    }


async def test_widget(pg: asyncpg.Connection) -> None:
    layer = await add_layer(pg)
    project = await add_project(pg, "Grünflächenplan")
    lp = await add_layer_project(pg, layer, project)
    await pg.execute(
        f"UPDATE {SCHEMA}.project SET builder_config = $2::jsonb WHERE id = $1",
        project,
        _j(
            _dashboard(
                {
                    "type": "categories_chart",
                    "setup": {
                        "title": "Betreiber",
                        "layer_project_id": lp,
                        "column_name": "betreiber",
                    },
                    "options": {},
                },
                # Another layer's widget naming the same column is not a place.
                {
                    "type": "categories_chart",
                    "setup": {"layer_project_id": lp + 1000, "column_name": "art"},
                },
            )
        ),
    )

    found = await columns_in_use(pg, SCHEMA, layer, ["betreiber", "art"])

    assert found == {
        "betreiber": [
            ColumnPlace(
                kind="widget",
                project_id=project,
                project_name="Grünflächenplan",
                workflow_id=None,
                label='Widget "Betreiber" in the dashboard of project Grünflächenplan',
            )
        ]
    }


async def test_unused(pg: asyncpg.Connection) -> None:
    layer = await add_layer(pg)
    project = await add_project(pg, "Grünflächenplan")
    await add_layer_project(pg, layer, project, style=_style(fill={"color": "#fff"}))

    assert await columns_in_use(pg, SCHEMA, layer, ["betreiber"]) == {}


async def test_unknown_layer(pg: asyncpg.Connection) -> None:
    assert await columns_in_use(pg, SCHEMA, uuid.uuid4(), ["betreiber"]) == {}


async def test_every_place_of_a_layer(pg: asyncpg.Connection) -> None:
    """The dataset's own style, a project layer's style, filter, popup and
    table, a dashboard filter targeting the layer, the dashboard search, a
    report's atlas, a workflow tool downstream of the layer, and a project in
    the trash."""
    layer = await add_layer(
        pg,
        other_properties={"table_config": {"frozen_columns": ["c_table_ds"]}},
    )
    await pg.execute(
        f"INSERT INTO {SCHEMA}.layer_style (layer_id, name, document) "
        "VALUES ($1, 'Default', $2::jsonb)",
        layer,
        _j(_style(fill={"color": ["get", "c_ds_style"]})),
    )
    project = await add_project(pg, "Grünflächenplan")
    lp = await add_layer_project(
        pg,
        layer,
        project,
        style={
            **_style(fill={"color": "#fff"}),
            "classify": [{"field": "c_style", "method": "quantile"}],
            "popup": {
                "blocks": [{"type": "field_list", "fields": [{"field": "c_popup"}]}]
            },
        },
        query={"cql": {"op": "=", "args": [{"property": "c_filter"}, 1]}},
        other_properties={"table_config": {"column_widths": {"c_table": 120}}},
    )
    other_layer = await add_layer(pg, "Bäume")
    other_lp = await add_layer_project(pg, other_layer, project, "Bäume")
    await pg.execute(
        f"UPDATE {SCHEMA}.project SET builder_config = $2::jsonb WHERE id = $1",
        project,
        _j(
            _dashboard(
                {
                    "type": "filter",
                    "setup": {
                        "title": "Art",
                        "layer_project_id": other_lp,
                        "column_name": "c_other",
                    },
                    "options": {
                        "target_layers": [
                            {"layer_project_id": lp, "column_name": "c_target"}
                        ]
                    },
                },
                search=[{"layer_project_id": lp, "columns": ["c_search"]}],
            )
        ),
    )
    await pg.execute(
        f"INSERT INTO {SCHEMA}.report_layout (id, project_id, name, config) "
        "VALUES ($1, $2, 'Steckbriefe', $3::jsonb)",
        uuid.uuid4(),
        project,
        _j(
            {
                "elements": [],
                "atlas": {
                    "enabled": True,
                    "coverage": {"type": "feature", "layer_project_id": lp},
                    "page_label": {"template": "{feature.c_report}"},
                },
            }
        ),
    )
    trashed = await add_project(pg, "Alt", trashed=True)
    await add_workflow(
        pg,
        trashed,
        "Puffer",
        {
            "nodes": [
                {
                    "id": "d",
                    "type": "dataset",
                    "data": {"type": "dataset", "projectLayerId": lp},
                },
                {
                    "id": "t",
                    "type": "tool",
                    "data": {
                        "type": "tool",
                        "processId": "buffer",
                        "config": {"field": "c_tool"},
                    },
                },
                {
                    "id": "x",
                    "type": "tool",
                    "data": {"type": "tool", "config": {"field": "c_unlinked"}},
                },
            ],
            "edges": [{"source": "d", "target": "t"}],
        },
    )
    columns = [
        "c_table_ds",
        "c_ds_style",
        "c_style",
        "c_popup",
        "c_filter",
        "c_table",
        "c_other",
        "c_target",
        "c_search",
        "c_report",
        "c_tool",
        "c_unlinked",
    ]

    found = await columns_in_use(pg, SCHEMA, layer, columns)

    labels = {
        name: [(p.kind, p.label) for p in places] for name, places in found.items()
    }
    assert labels == {
        "c_table_ds": [("table", "Table of Spielplätze (the dataset)")],
        "c_ds_style": [("style", "Style of Spielplätze (the dataset)")],
        "c_style": [("style", "Style of Spielplätze in project Grünflächenplan")],
        "c_popup": [("popup", "Popup of Spielplätze in project Grünflächenplan")],
        "c_filter": [("filter", "Filter of Spielplätze in project Grünflächenplan")],
        "c_table": [("table", "Table of Spielplätze in project Grünflächenplan")],
        "c_target": [
            (
                "project_filter",
                'Filter "Art" in the dashboard of project Grünflächenplan',
            )
        ],
        "c_search": [("widget", "Search of the dashboard of project Grünflächenplan")],
        "c_report": [("report", "Report Steckbriefe in project Grünflächenplan")],
        "c_tool": [("workflow", "Workflow Puffer in project Alt (in trash)")],
    }


async def test_workflow_of_a_layer_in_no_project(pg: asyncpg.Connection) -> None:
    """The Dataset Explorer adds a layer to a workflow by its id alone."""
    layer = await add_layer(pg)
    project = await add_project(pg, "Analysen")
    workflow = await add_workflow(
        pg,
        project,
        "Zählung",
        {
            "nodes": [
                {
                    "id": "d",
                    "type": "dataset",
                    "data": {
                        "type": "dataset",
                        "layerId": str(layer),
                        "filter": _filter("art", "x"),
                    },
                }
            ],
            "edges": [],
        },
    )

    assert await columns_in_use(pg, SCHEMA, layer, ["art"]) == {
        "art": [
            ColumnPlace(
                kind="workflow",
                project_id=project,
                project_name="Analysen",
                workflow_id=workflow,
                label="Workflow Zählung in project Analysen",
            )
        ]
    }


async def set_dashboard(
    pg: asyncpg.Connection, project: uuid.UUID, config: Any
) -> None:
    await pg.execute(
        f"UPDATE {SCHEMA}.project SET builder_config = $2::jsonb WHERE id = $1",
        project,
        _j(config),
    )


async def add_report(
    pg: asyncpg.Connection, project: uuid.UUID, name: str, config: Any
) -> None:
    await pg.execute(
        f"INSERT INTO {SCHEMA}.report_layout (id, project_id, name, config) "
        "VALUES ($1, $2, $3, $4::jsonb)",
        uuid.uuid4(),
        project,
        name,
        _j(config),
    )


def _kinds(found: dict[str, list[ColumnPlace]]) -> dict[str, list[tuple[str, str]]]:
    return {name: [(p.kind, p.label) for p in places] for name, places in found.items()}


async def test_filter_widget_on_the_layer(pg: asyncpg.Connection) -> None:
    layer = await add_layer(pg)
    project = await add_project(pg, "Grünflächenplan")
    lp = await add_layer_project(pg, layer, project)
    await set_dashboard(
        pg,
        project,
        _dashboard(
            {
                "type": "filter",
                "setup": {
                    "title": "Betreiber",
                    "layer_project_id": lp,
                    "column_name": "betreiber",
                },
                "options": {},
            }
        ),
    )

    found = await columns_in_use(pg, SCHEMA, layer, ["betreiber"])

    assert _kinds(found) == {
        "betreiber": [
            (
                "project_filter",
                'Filter "Betreiber" in the dashboard of project Grünflächenplan',
            )
        ]
    }


async def test_legacy_properties_and_charts(pg: asyncpg.Connection) -> None:
    """Pre-GOAT-Style properties: text_label, interaction and the rest; the
    layer's chart settings; a template copy says so."""
    layer = await add_layer(pg)
    project = await add_project(pg, "Vorlage", template=True)
    await add_layer_project(
        pg,
        layer,
        project,
        properties={
            "color_field": {"name": "c_style", "type": "string"},
            "text_label": {"field": "c_label", "size": 12},
            "interaction": [
                {"type": "field_list", "attributes": [{"name": "c_popup"}]}
            ],
        },
        charts={"x_label": "c_chart", "y_label": "anzahl"},
    )

    found = await columns_in_use(
        pg, SCHEMA, layer, ["c_style", "c_label", "c_popup", "c_chart"]
    )

    where = "of Spielplätze in project Vorlage (template copy)"
    assert _kinds(found) == {
        "c_style": [("style", f"Style {where}")],
        "c_label": [("labels", f"Labels {where}")],
        "c_popup": [("popup", f"Popup {where}")],
        "c_chart": [("widget", f"Chart {where}")],
    }


async def test_report_map_with_locked_styles(pg: asyncpg.Connection) -> None:
    """A map element that locked the layer's style keeps its own copy of it;
    another layer's locked style is not read."""
    layer = await add_layer(pg)
    project = await add_project(pg, "Grünflächenplan")
    lp = await add_layer_project(pg, layer, project)
    trees = await add_layer(pg, "Bäume")
    other_lp = await add_layer_project(pg, trees, project, "Bäume")
    await add_report(
        pg,
        project,
        "Übersicht",
        {
            "elements": [
                {
                    "id": str(uuid.uuid4()),
                    "type": "map",
                    "config": {
                        "lock_layers": True,
                        "lock_styles": True,
                        "locked_layer_ids": [lp, other_lp],
                        "locked_layer_styles": {
                            str(lp): _style(label={"text": "{betreiber}"}),
                            str(other_lp): _style(label={"text": "{art}"}),
                        },
                    },
                    "map_config": {"layers": [lp, other_lp]},
                }
            ],
            "atlas": {"enabled": False},
        },
    )

    found = await columns_in_use(pg, SCHEMA, layer, ["betreiber", "art"])

    assert _kinds(found) == {
        "betreiber": [
            (
                "labels",
                "Labels of Spielplätze locked in report Übersicht "
                "in project Grünflächenplan",
            )
        ]
    }


async def test_report_map_locked_basemap_is_not_read(
    pg: asyncpg.Connection,
) -> None:
    """A locked map may keep its basemap as a whole MapLibre style, whose keys
    and values (layer ids, source layers) are no columns of the layer."""
    layer = await add_layer(pg)
    project = await add_project(pg, "Grünflächenplan")
    lp = await add_layer_project(pg, layer, project)
    await add_report(
        pg,
        project,
        "Übersicht",
        {
            "elements": [
                {
                    "id": str(uuid.uuid4()),
                    "type": "map",
                    "config": {
                        "lock_layers": True,
                        "locked_layer_ids": [lp],
                        "locked_basemap_url": {
                            "version": 8,
                            "sources": {},
                            "layers": [
                                {
                                    "id": "betrieb",
                                    "type": "fill",
                                    "source-layer": "art",
                                    "metadata": {"betreiber": True},
                                }
                            ],
                        },
                    },
                    "map_config": {"layers": [lp]},
                }
            ],
            "atlas": {"enabled": False},
        },
    )

    assert await columns_in_use(pg, SCHEMA, layer, ["betreiber", "art"]) == {}


async def test_atlas_text_elements(pg: asyncpg.Connection) -> None:
    """With the layer as atlas coverage, every element's feature placeholders
    count; other words in the text do not."""
    layer = await add_layer(pg)
    project = await add_project(pg, "Grünflächenplan")
    lp = await add_layer_project(pg, layer, project)
    await add_report(
        pg,
        project,
        "Steckbriefe",
        {
            "elements": [
                {
                    "id": str(uuid.uuid4()),
                    "type": "text",
                    "config": {
                        "setup": {
                            "text": "<p>Betreiber: {{@feature.betreiber}}, "
                            "Seite {{@page_number}} flaeche</p>"
                        }
                    },
                }
            ],
            "atlas": {
                "enabled": True,
                "coverage": {"type": "feature", "layer_project_id": lp},
            },
        },
    )

    found = await columns_in_use(pg, SCHEMA, layer, ["betreiber", "flaeche"])

    assert _kinds(found) == {
        "betreiber": [("report", "Report Steckbriefe in project Grünflächenplan")]
    }


def _workflow(*nodes: dict[str, Any], edges: list[tuple[str, str]]) -> dict[str, Any]:
    return {
        "nodes": [
            {"id": node["id"], "type": node["data"]["type"], "data": node["data"]}
            for node in nodes
        ],
        "edges": [{"source": a, "target": b} for a, b in edges],
    }


async def test_free_sql_in_workflows(pg: asyncpg.Connection) -> None:
    """A custom If expression and a custom SQL query downstream of the layer,
    and a custom SQL node reading the layer only as an additional layer."""
    layer = await add_layer(pg)
    project = await add_project(pg, "Analysen")
    dataset = {"id": "d", "data": {"type": "dataset", "layerId": str(layer)}}
    if_node = await add_workflow(
        pg,
        project,
        "Bedingung",
        _workflow(
            dataset,
            {
                "id": "i",
                "data": {
                    "type": "if",
                    "mode": "custom",
                    "customExpression": "flaeche > 100 AND betreiber IS NOT NULL",
                },
            },
            edges=[("d", "i")],
        ),
    )
    sql_node = await add_workflow(
        pg,
        project,
        "Abfrage",
        _workflow(
            dataset,
            {
                "id": "s",
                "data": {
                    "type": "tool",
                    "processId": "custom_sql",
                    "config": {"sql_query": 'SELECT t."traeger", t.art FROM input_1 t'},
                },
            },
            edges=[("d", "s")],
        ),
    )
    additional = await add_workflow(
        pg,
        project,
        "Verschnitt",
        _workflow(
            {
                "id": "s",
                "data": {
                    "type": "tool",
                    "processId": "custom_sql",
                    "config": {
                        "sql_query": "SELECT b.oeffnung FROM input_1 a JOIN sp b ON true",
                        "additional_layers": [
                            {
                                "layerId": str(layer),
                                "alias": "sp",
                                "layerName": "Spielplätze",
                            }
                        ],
                    },
                },
            },
            edges=[],
        ),
    )
    columns = ["flaeche", "betreiber", "traeger", "art", "oeffnung", "input_1"]

    found = await columns_in_use(pg, SCHEMA, layer, columns + ["fla"])

    workflow_ids = {
        name: {p.workflow_id for p in places} for name, places in found.items()
    }
    assert workflow_ids == {
        "flaeche": {if_node},
        "betreiber": {if_node},
        "traeger": {sql_node},
        "art": {sql_node},
        "oeffnung": {additional},
        # Conservative: any identifier of a query counts, a table alias too.
        "input_1": {sql_node, additional},
    }


async def test_free_sql_in_dashboard_widgets(pg: asyncpg.Connection) -> None:
    """A table widget's SQL query and a statistic written as an expression."""
    layer = await add_layer(pg)
    project = await add_project(pg, "Grünflächenplan")
    lp = await add_layer_project(pg, layer, project)
    await set_dashboard(
        pg,
        project,
        _dashboard(
            {
                "type": "table",
                "setup": {
                    "title": "Liste",
                    "layer_project_id": lp,
                    "query_mode": "sql",
                    "sql_query": "SELECT betreiber, count(*) FROM layer GROUP BY 1",
                },
            },
            {
                "type": "numbers",
                "setup": {
                    "title": "Fläche",
                    "layer_project_id": lp,
                    "operation_type": "expression",
                    "operation_value": "sum(flaeche) / 10000",
                },
            },
            {
                # Not an expression: the value is not read as SQL.
                "type": "numbers",
                "setup": {
                    "title": "Summe",
                    "layer_project_id": lp,
                    "operation_type": "sum",
                    "operation_value": "sum(art)",
                },
            },
        ),
    )

    found = await columns_in_use(pg, SCHEMA, layer, ["betreiber", "flaeche", "art"])

    assert _kinds(found) == {
        "betreiber": [
            ("widget", 'Widget "Liste" in the dashboard of project Grünflächenplan')
        ],
        "flaeche": [
            ("widget", 'Widget "Fläche" in the dashboard of project Grünflächenplan')
        ],
    }


def _snapshot(layer: uuid.UUID, snapshot_lp: int) -> dict[str, Any]:
    """A published config as core writes it, for one project layer of ``layer``."""
    return {
        "layers": [
            {
                "id": snapshot_lp,
                "layer_id": str(layer),
                "name": "Spielplätze",
                "properties": None,
                "other_properties": None,
                "query": {
                    "cql": {"op": "=", "args": [{"property": "c_pub_filter"}, 1]}
                },
                "charts": None,
            },
            {"id": snapshot_lp + 1, "layer_id": str(uuid.uuid4()), "name": "Bäume"},
        ],
        "styles": {
            str(snapshot_lp): [
                {"name": "Style 1", "document": _style(label={"text": "{c_pub_label}"})}
            ],
            str(snapshot_lp + 1): [
                {"name": "Style 1", "document": _style(label={"text": "{c_foreign}"})}
            ],
        },
        "project": {
            "name": "Grünflächenplan",
            "builder_config": _dashboard(
                {
                    "type": "categories_chart",
                    "setup": {
                        "title": "Betreiber",
                        "layer_project_id": snapshot_lp,
                        "column_name": "c_pub_widget",
                    },
                }
            ),
        },
    }


async def test_published_snapshot(pg: asyncpg.Connection) -> None:
    """A published project's frozen layers, styles and dashboard count, under
    the snapshot's own project layer ids, and are never replaceable."""
    layer = await add_layer(pg)
    project = await add_project(pg, "Grünflächenplan")
    await pg.execute(
        f"INSERT INTO {SCHEMA}.project_public (project_id, password, config) "
        "VALUES ($1, 'secret', $2::jsonb)",
        project,
        _j(_snapshot(layer, 9000)),
    )

    found = await columns_in_use(
        pg, SCHEMA, layer, ["c_pub_filter", "c_pub_label", "c_pub_widget", "c_foreign"]
    )

    assert _kinds(found) == {
        "c_pub_filter": [
            ("filter", "Filter of Spielplätze in project Grünflächenplan (published)")
        ],
        "c_pub_label": [
            ("labels", "Labels of Spielplätze in project Grünflächenplan (published)")
        ],
        "c_pub_widget": [
            (
                "widget",
                'Widget "Betreiber" in the dashboard of project Grünflächenplan '
                "(published)",
            )
        ],
    }
    places = [p for ps in found.values() for p in ps]
    assert all(p.published and not replaceable(p) for p in places)
    assert {p.project_id for p in places} == {project}


@pytest.mark.parametrize(
    ("grant", "sees_snapshots"),
    [
        # What core's goat_job_grants() gives tools jobs: never the password.
        ("SELECT (project_id, config)", True),
        # A deployment whose grants predate that: the snapshots are skipped
        # rather than the whole check failing.
        (None, False),
    ],
)
async def test_published_snapshots_as_a_job_login(
    pg: asyncpg.Connection, grant: str | None, sees_snapshots: bool
) -> None:
    layer = await add_layer(pg)
    project = await add_project(pg, "Grünflächenplan")
    await pg.execute(
        f"INSERT INTO {SCHEMA}.project_public (project_id, password, config) "
        "VALUES ($1, 'secret', $2::jsonb)",
        project,
        _j(_snapshot(layer, 9000)),
    )
    role = f"columns_in_use_test_{os.getpid()}"
    await pg.execute(f"DROP ROLE IF EXISTS {role}")
    await pg.execute(f"CREATE ROLE {role} NOLOGIN")
    try:
        await pg.execute(f"GRANT USAGE ON SCHEMA {SCHEMA} TO {role}")
        for table in (
            "layer",
            "project",
            "layer_project",
            "layer_style",
            "workflow",
            "report_layout",
        ):
            await pg.execute(f"GRANT SELECT ON {SCHEMA}.{table} TO {role}")
        if grant:
            await pg.execute(f"GRANT {grant} ON {SCHEMA}.project_public TO {role}")
        await pg.execute(f"SET ROLE {role}")
        try:
            found = await columns_in_use(pg, SCHEMA, layer, ["c_pub_label"])
        finally:
            await pg.execute("RESET ROLE")
    finally:
        await pg.execute(f"DROP OWNED BY {role}")
        await pg.execute(f"DROP ROLE {role}")

    assert bool(found) is sees_snapshots
    assert all(p.published for p in found.get("c_pub_label", []))
