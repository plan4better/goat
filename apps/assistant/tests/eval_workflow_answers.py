"""Hand-written right answers to the workflow suite's tasks from wf-14 on:
the calls and the text a model should make. Each proves that its task can be
passed through the stand-ins and that the checks read what the answer writes
(``test_eval_workflow_tasks``). A task that asks for something the tools
cannot do is answered in text only."""

from typing import Any

from evals.backends import EDIT_WORKFLOW_ID

Call = tuple[str, dict[str, Any]]


def _ds(step: str, layer: int, **extra: Any) -> dict[str, Any]:
    return {"id": step, "kind": "dataset", "layer": layer, **extra}


def _tool(step: str, tool: str, **settings: Any) -> dict[str, Any]:
    return {"id": step, "kind": "tool", "tool": tool, "settings": settings}


def _save(name: str, step: str = "save") -> dict[str, Any]:
    return {"id": step, "kind": "export", "name": name}


def _link(source: str, target: str, handle: str | None = None) -> dict[str, Any]:
    return {"from": source, "to": target, **({"input": handle} if handle else {})}


def _note(step: str, text: str) -> dict[str, Any]:
    return {"id": f"note-{step}", "near": [step], "text": text}


def _sum(field: str) -> dict[str, Any]:
    return {"column_statistics": [{"operation": "sum", "field": field}]}


def _create(draft: dict[str, Any]) -> list[Call]:
    return [
        ("workflow_check_draft", {"draft": draft}),
        ("workflow_create", {"draft": draft}),
    ]


def _created(draft: dict[str, Any], answer: str, *more: Call) -> tuple[list[Call], str]:
    return [*_create(draft), *more], answer


WHY = "No standard tool does this step, so it is SQL."

PT = {
    "name": "Reach by public transport from the main station",
    "steps": [
        _ds(
            "station",
            52,
            filter={"where": [{"field": "name", "op": "=", "value": "Hauptbahnhof"}]},
        ),
        _tool(
            "pt",
            "catchment_area_v2",
            routing_mode="pt",
            max_cost=30,
            steps=1,
            pt_day="weekday",
            pt_start_time=25200,
            pt_end_time=32400,
        ),
        _save("Reach within 30 minutes"),
    ],
    "connections": [_link("station", "pt", "starting_points"), _link("pt", "save")],
}
UNDERSUPPLY = {
    "name": "Einwohner ohne Supermarkt im Umkreis von 1 km",
    "steps": [
        _ds("shops", 34),
        _ds("people", 33),
        _tool(
            "walk",
            "catchment_area_v2",
            routing_mode="walking",
            cost_type="distance",
            max_cost=1000,
            steps=1,
        ),
        _tool("gap", "difference"),
        _tool("count", "aggregate_polygon", area_type="polygon", **_sum("einwohner")),
        _save("Einwohner ohne Nahversorgung"),
    ],
    "connections": [
        _link("shops", "walk", "starting_points"),
        _link("people", "gap", "input_layer_id"),
        _link("walk", "gap", "overlay_layer_id"),
        _link("gap", "count", "area_layer_id"),
        _link("people", "count", "source_layer_id"),
        _link("count", "save"),
    ],
}
STOPS_PER_DISTRICT = {
    "name": "Haltestellen je Bezirk",
    "steps": [
        _ds("stops", 51),
        _ds("districts", 35),
        _tool(
            "join",
            "join",
            use_attribute_relationship=False,
            use_spatial_relationship=True,
            spatial_relationship="intersects",
            join_operation="one_to_one",
            add_join_fields=True,
            join_fields=["name"],
        ),
        _tool("count", "aggregate_points", area_type="polygon", **_sum("abfahrten")),
        _save("Haltestellen je Bezirk"),
    ],
    "connections": [
        _link("stops", "join", "target_layer_id"),
        _link("districts", "join", "join_layer_id"),
        _link("districts", "count", "area_layer_id"),
        _link("stops", "count", "source_layer_id"),
        _link("count", "save"),
    ],
}


def _join_step(step: str) -> dict[str, Any]:
    return _tool(
        step,
        "join",
        use_attribute_relationship=False,
        use_spatial_relationship=True,
        spatial_relationship="intersects",
        join_type="left",
        join_operation="one_to_one",
        add_join_fields=True,
        join_fields=["travel_cost"],
    )


SCORE = {
    "name": "Erreichbarkeitspunkte je Schule",
    "steps": [
        _ds("schools", 31),
        _ds("stops", 51),
        _ds("parks", 53),
        _ds("shops", 34),
        _tool(
            "walk_stops",
            "catchment_area_v2",
            routing_mode="walking",
            max_cost=5,
            steps=1,
        ),
        _tool(
            "walk_parks",
            "catchment_area_v2",
            routing_mode="walking",
            max_cost=5,
            steps=1,
        ),
        _tool(
            "walk_shops",
            "catchment_area_v2",
            routing_mode="walking",
            max_cost=5,
            steps=1,
        ),
        _join_step("with_stops"),
        _join_step("with_parks"),
        _join_step("with_shops"),
        _tool(
            "score",
            "custom_sql",
            sql_query=(
                "SELECT *, (join_travel_cost IS NOT NULL)::INT "
                "+ (join_join_travel_cost IS NOT NULL)::INT "
                "+ (join_join_join_travel_cost IS NOT NULL)::INT AS punkte FROM input_1"
            ),
        ),
        _save("Schulen mit Punktzahl"),
    ],
    "connections": [
        _link("stops", "walk_stops", "starting_points"),
        _link("parks", "walk_parks", "starting_points"),
        _link("shops", "walk_shops", "starting_points"),
        _link("schools", "with_stops", "target_layer_id"),
        _link("walk_stops", "with_stops", "join_layer_id"),
        _link("with_stops", "with_parks", "target_layer_id"),
        _link("walk_parks", "with_parks", "join_layer_id"),
        _link("with_parks", "with_shops", "target_layer_id"),
        _link("walk_shops", "with_shops", "join_layer_id"),
        _link("with_shops", "score", "input_layer_1_id"),
        _link("score", "save"),
    ],
    "notes": [
        _note(
            "score",
            "Ein Punkt je Haltestelle, Park und Supermarkt in 5 Minuten Fußweg. "
            "Kein Standardwerkzeug vergibt Punkte nach mehreren Kriterien, darum ist dieser Schritt SQL.",
        )
    ],
}
PRIORITY = {
    "name": "Priority score of the stops",
    "variables": [
        {
            "name": "w_residents",
            "type": "number",
            "defaultValue": 50,
            "label": "Weight residents",
        },
        {
            "name": "w_seniors",
            "type": "number",
            "defaultValue": 30,
            "label": "Weight seniors",
        },
        {
            "name": "w_departures",
            "type": "number",
            "defaultValue": 20,
            "label": "Weight departures",
        },
    ],
    "steps": [
        _ds("stops", 51),
        _ds("people", 33),
        _ds("seniors", 70),
        _tool(
            "score",
            "custom_sql",
            sql_query=(
                "SELECT s.*, "
                "{{@w_residents}} * r.einwohner / 1000.0 + {{@w_seniors}} * q.anteil "
                "+ {{@w_departures}} * s.abfahrten / 100.0 AS score, "
                "ROW_NUMBER() OVER (ORDER BY s.abfahrten DESC) AS rang "
                "FROM input_1 s CROSS JOIN (SELECT sum(einwohner) AS einwohner FROM input_2) r "
                "CROSS JOIN (SELECT avg(anteil_senioren) AS anteil FROM input_3) q "
                "QUALIFY rang <= 20"
            ),
        ),
        _save("Top 20 stops"),
    ],
    "connections": [
        _link("stops", "score", "input_layer_1_id"),
        _link("people", "score", "input_layer_2_id"),
        _link("seniors", "score", "input_layer_3_id"),
        _link("score", "save"),
    ],
    "notes": [_note("score", "The weights are workflow variables. " + WHY)],
}
PRIMARY = {
    "name": "Grundschulen",
    "steps": [
        _ds(
            "schools",
            31,
            filter={
                "where": [{"field": "schulart", "op": "=", "value": "Grundschule"}]
            },
        ),
        _save("Grundschulen"),
    ],
    "connections": [_link("schools", "save")],
}
MERGED = {
    "name": "Apotheken und Praxen",
    "steps": [
        _ds("pharmacies", 54),
        _ds("doctors", 55),
        _tool("all", "merge"),
        _save("Apotheken und Ärzte"),
    ],
    "connections": [
        _link("pharmacies", "all", "input_path_1"),
        _link("doctors", "all", "input_path_2"),
        _link("all", "save"),
    ],
}
KITA_GAP = {
    "name": "Children without a Kita nearby",
    "steps": [
        _ds("kitas", 56),
        _ds("children", 57),
        _tool(
            "walk", "catchment_area_v2", routing_mode="walking", max_cost=10, steps=1
        ),
        _tool("gap", "difference"),
        _tool("count", "aggregate_polygon", area_type="polygon", **_sum("kinder_u6")),
        _save("Uncovered children"),
    ],
    "connections": [
        _link("kitas", "walk", "starting_points"),
        _link("children", "gap", "input_layer_id"),
        _link("walk", "gap", "overlay_layer_id"),
        _link("gap", "count", "area_layer_id"),
        _link("children", "count", "source_layer_id"),
        _link("count", "save"),
    ],
    "notes": [
        _note(
            "gap", "Areas with children that no Kita reaches within 10 minutes on foot."
        )
    ],
}
KITA_SITES = {
    "name": "Best three sites for a Kita",
    "steps": [
        _ds("sites", 58),
        _ds("kitas", 56),
        _ds("children", 57),
        _tool(
            "walk", "catchment_area_v2", routing_mode="walking", max_cost=10, steps=1
        ),
        _tool(
            "rank",
            "custom_sql",
            sql_query="SELECT *, ROW_NUMBER() OVER (ORDER BY id) AS rang FROM input_1 QUALIFY rang <= 3",
        ),
        _save("Best three sites"),
    ],
    "connections": [
        _link("sites", "walk", "starting_points"),
        _link("walk", "rank", "input_layer_1_id"),
        _link("rank", "save"),
    ],
    "notes": [
        _note(
            "rank",
            "The sites are ranked by the children they would reach that no Kita reaches yet. "
            "No standard tool ranks sites, so this step is SQL.",
        )
    ],
}
OIL_BUILDINGS = {
    "name": "Oil-heated buildings with a high heat demand",
    "steps": [
        _ds(
            "buildings",
            59,
            filter={
                "where": [
                    {"field": "baujahr", "op": "<", "value": 1980},
                    {"field": "heizung", "op": "=", "value": "Öl"},
                    {"field": "waermebedarf", "op": ">", "value": 100},
                ]
            },
        ),
        _save("Buildings to renovate"),
    ],
    "connections": [_link("buildings", "save")],
}
SOLAR = {
    "name": "Flächen für Freiflächen-Solaranlagen",
    "steps": [
        _ds("land", 64),
        _ds("nature", 61),
        _ds("protected", 62),
        _ds("flood", 63),
        _tool("both", "union"),
        _tool("all", "union"),
        _tool("free", "difference"),
        _save("Geeignete Flächen"),
    ],
    "connections": [
        _link("nature", "both", "input_layer_id"),
        _link("protected", "both", "overlay_layer_id"),
        _link("both", "all", "input_layer_id"),
        _link("flood", "all", "overlay_layer_id"),
        _link("land", "free", "input_layer_id"),
        _link("all", "free", "overlay_layer_id"),
        _link("free", "save"),
    ],
    "notes": [
        _note(
            "both",
            "Naturschutz- und Schutzgebiete werden zu einer Ausschlussfläche vereint.",
        ),
        _note(
            "all",
            "Die 100-jährlichen Überschwemmungsgebiete kommen zur Ausschlussfläche hinzu.",
        ),
        _note("free", "Von den Freiflächen wird die Ausschlussfläche abgezogen."),
    ],
}
DOCUMENTED = {
    "name": "Supermarket reach",
    "steps": [
        _ds("shops", 34),
        _tool(
            "walk", "catchment_area_v2", routing_mode="walking", max_cost=15, steps=1
        ),
        _save("Supermarket reach"),
    ],
    "connections": [_link("shops", "walk", "starting_points"), _link("walk", "save")],
    "notes": [
        _note(
            "walk",
            "The supermarkets are the start points; the area reached on foot within 15 minutes is drawn around them.",
        )
    ],
}
BIKE = {
    "name": "Einwohner im 10-Minuten-Radius der Bahnhöfe",
    "steps": [
        _ds("stations", 52),
        _ds("people", 33),
        _tool(
            "bike", "catchment_area_v2", routing_mode="bicycle", max_cost=10, steps=1
        ),
        _tool("count", "aggregate_polygon", area_type="polygon", **_sum("einwohner")),
        _save("Einwohner im Radius"),
    ],
    "connections": [
        _link("stations", "bike", "starting_points"),
        _link("bike", "count", "area_layer_id"),
        _link("people", "count", "source_layer_id"),
        _link("count", "save"),
    ],
}
SCENARIO = {
    "name": "Supermarkets with the planned sites",
    "steps": [
        _ds("shops", 34),
        _ds("planned", 69),
        _tool("all", "merge"),
        _tool(
            "walk", "catchment_area_v2", routing_mode="walking", max_cost=15, steps=1
        ),
        _save("Reach with planned supermarkets"),
    ],
    "connections": [
        _link("shops", "all", "input_path_1"),
        _link("planned", "all", "input_path_2"),
        _link("all", "walk", "starting_points"),
        _link("walk", "save"),
    ],
    "notes": [
        _note(
            "all",
            "Existing and planned supermarkets are merged before the catchment is drawn.",
        )
    ],
}
DOCTORS = {
    "name": "Doctors by capacity",
    "steps": [
        _ds("doctors", 55),
        _ds("people", 33),
        _tool(
            "access",
            "heatmap_2sfca",
            routing_mode="walking",
            demand_field="einwohner",
            opportunity_1_potential_type="field",
            opportunity_1_potential_field="kapazitaet",
            opportunity_1_max_cost=15,
        ),
        _save("Doctors by capacity"),
    ],
    "connections": [
        _link("doctors", "access", "opportunity_layer_1_id"),
        _link("people", "access", "demand_layer_id"),
        _link("access", "save"),
    ],
}
PLAYGROUNDS = {
    "name": "Spielplätze je Bezirk",
    "steps": [
        _ds("playgrounds", 65),
        _ds("districts", 35),
        _tool(
            "count",
            "aggregate_points",
            area_type="polygon",
            column_statistics=[{"operation": "count"}],
        ),
        _save("Bezirke mit Spielplätzen"),
    ],
    "connections": [
        _link("playgrounds", "count", "source_layer_id"),
        _link("districts", "count", "area_layer_id"),
        _link("count", "save"),
    ],
}
KITA_RATIO = {
    "name": "Kita places per child",
    "steps": [
        _ds("kitas", 56),
        _ds("children", 57),
        _ds("districts", 35),
        _tool("places", "aggregate_points", area_type="polygon", **_sum("plaetze")),
        _tool("kids", "aggregate_polygon", area_type="polygon", **_sum("kinder_u6")),
        _tool(
            "ratio",
            "custom_sql",
            sql_query=(
                "SELECT a.*, LEAST(100.0, 100.0 * a.sum_plaetze / NULLIF(b.sum_kinder_u6, 0)) "
                "AS places_per_child_pct FROM input_1 a JOIN input_2 b ON a.id = b.id"
            ),
        ),
        _save("Kita places per child"),
    ],
    "connections": [
        _link("kitas", "places", "source_layer_id"),
        _link("districts", "places", "area_layer_id"),
        _link("children", "kids", "source_layer_id"),
        _link("districts", "kids", "area_layer_id"),
        _link("places", "ratio", "input_layer_1_id"),
        _link("kids", "ratio", "input_layer_2_id"),
        _link("ratio", "save"),
    ],
    "notes": [
        _note(
            "ratio",
            "Places per child, capped at 100 percent, empty when a district has no children. "
            + WHY,
        )
    ],
}
PARCELS = {
    "name": "Parcels mostly within reach",
    "steps": [
        _ds("parcels", 66),
        _ds("shops", 34),
        _tool(
            "walk", "catchment_area_v2", routing_mode="walking", max_cost=10, steps=1
        ),
        _tool(
            "keep",
            "custom_sql",
            sql_query=(
                "SELECT p.* FROM input_1 p JOIN input_2 c ON ST_Intersects(p.geometry, c.geometry) "
                "GROUP BY ALL HAVING SUM(ST_Area(ST_Intersection(p.geometry, c.geometry))) "
                "/ ST_Area(p.geometry) >= 0.3"
            ),
        ),
        _save("Parcels with 30 percent reach"),
    ],
    "connections": [
        _link("shops", "walk", "starting_points"),
        _link("parcels", "keep", "input_layer_1_id"),
        _link("walk", "keep", "input_layer_2_id"),
        _link("keep", "save"),
    ],
    "notes": [
        _note(
            "keep",
            "Keeps parcels whose area is at least 30 percent inside the catchment. "
            + WHY,
        )
    ],
}
SALES_CLASS = {
    "name": "Sales class per store",
    "steps": [
        _ds("stores", 67),
        _ds("bands", 68),
        _tool(
            "classify",
            "custom_sql",
            sql_query=(
                "SELECT s.*, b.klasse AS verkaufsklasse FROM input_1 s JOIN input_2 b "
                "ON s.verkaufsflaeche_m2 >= b.von AND (b.bis IS NULL OR s.verkaufsflaeche_m2 < b.bis)"
            ),
        ),
        _save("Stores with sales class"),
    ],
    "connections": [
        _link("stores", "classify", "input_layer_1_id"),
        _link("bands", "classify", "input_layer_2_id"),
        _link("classify", "save"),
    ],
    "notes": [
        _note("classify", "The join tool matches equal keys only, a range needs SQL.")
    ],
}
RING = {
    "name": "Ring of the 10 minute band with enough residents",
    "variables": [
        {
            "name": "min_residents",
            "type": "number",
            "defaultValue": 100,
            "label": "Minimum residents",
        }
    ],
    "steps": [
        _ds("shops", 34),
        _ds("people", 33),
        _tool(
            "walk",
            "catchment_area_v2",
            routing_mode="walking",
            max_cost=10,
            steps=2,
            step_sizes=[5, 10],
        ),
        _tool("count", "aggregate_polygon", area_type="polygon", **_sum("einwohner")),
        _tool(
            "keep",
            "custom_sql",
            sql_query="SELECT * FROM input_1 WHERE sum_einwohner >= {{@min_residents}}",
        ),
        _save("Ring with enough residents"),
    ],
    "connections": [
        _link("shops", "walk", "starting_points"),
        _link("walk", "count", "area_layer_id"),
        _link("people", "count", "source_layer_id"),
        _link("count", "keep", "input_layer_1_id"),
        _link("keep", "save"),
    ],
    "notes": [
        _note(
            "keep",
            "The threshold is a variable, which a dataset filter cannot take. " + WHY,
        )
    ],
}
HEATING = {
    "name": "Buildings in the district heating area per district",
    "steps": [
        _ds("buildings", 59),
        _ds("heating", 60),
        _ds("districts", 35),
        _tool("inside", "intersection"),
        _tool(
            "count",
            "aggregate_points",
            area_type="polygon",
            column_statistics=[{"operation": "count"}],
        ),
        _save("Buildings per district"),
    ],
    "connections": [
        _link("buildings", "inside", "input_layer_id"),
        _link("heating", "inside", "overlay_layer_id"),
        _link("inside", "count", "source_layer_id"),
        _link("districts", "count", "area_layer_id"),
        _link("count", "save"),
    ],
    "notes": [
        _note("inside", "Keeps the buildings that lie in the district heating area.")
    ],
}
TOP5 = {
    "name": "Top 5 stops by departures",
    "steps": [
        _ds("stops", 51),
        _tool(
            "top",
            "custom_sql",
            sql_query="SELECT * FROM input_1 ORDER BY abfahrten DESC LIMIT 5",
        ),
        _save("Top 5 stops"),
    ],
    "connections": [_link("stops", "top", "input_layer_1_id"), _link("top", "save")],
    "notes": [
        _note(
            "top",
            "Keeps the five stops with the most departures. No standard tool ranks rows, so this step is SQL.",
        )
    ],
}
CLASSES = {
    "name": "Stops by departure class",
    "steps": [
        _ds("stops", 51),
        _tool(
            "classes",
            "custom_sql",
            sql_query=(
                "SELECT *, CASE WHEN abfahrten >= 300 THEN 'A' WHEN abfahrten >= 100 THEN 'B' "
                "ELSE 'C' END AS klasse FROM input_1"
            ),
        ),
        _save("Stops with class"),
    ],
    "connections": [
        _link("stops", "classes", "input_layer_1_id"),
        _link("classes", "save"),
    ],
    "notes": [
        _note(
            "classes",
            "Class A from 300 departures, B from 100, else C. No standard tool classifies by thresholds, so this step is SQL.",
        )
    ],
}

SPHEROID_NOTE = "Areas and lengths are measured on the spheroid in metres. No standard tool gives them, so this step is SQL."
BUFFER_SCHOOLS = {
    "name": "Puffer um die Schulen",
    "steps": [
        _ds("schools", 31),
        _tool("buffer", "buffer", distances=[300], units="meters", polygon_union=True),
        _save("Schulpuffer 300 m"),
    ],
    "connections": [
        _link("schools", "buffer", "input_layer_id"),
        _link("buffer", "save"),
    ],
}
CLIP_STOPS = {
    "name": "Haltestellen in Mitte",
    "steps": [
        _ds("stops", 51),
        _ds(
            "mitte",
            35,
            filter={"where": [{"field": "name", "op": "=", "value": "Mitte"}]},
        ),
        _tool("clip", "clip"),
        _save("Haltestellen in Mitte"),
    ],
    "connections": [
        _link("stops", "clip", "input_layer_id"),
        _link("mitte", "clip", "overlay_layer_id"),
        _link("clip", "save"),
    ],
}
FLOOD_AREA = {
    "name": "Flood zone area per district",
    "steps": [
        _ds("districts", 35),
        _ds("flood", 72),
        _tool("inside", "intersection"),
        _tool(
            "area",
            "custom_sql",
            sql_query=(
                "SELECT name, SUM(ST_Area_Spheroid(ST_FlipCoordinates(geometry))) / 10000.0 "
                "AS flaeche_ha FROM input_1 GROUP BY name"
            ),
        ),
        _save("Flood zone per district"),
    ],
    "connections": [
        _link("districts", "inside", "input_layer_id"),
        _link("flood", "inside", "overlay_layer_id"),
        _link("inside", "area", "input_layer_1_id"),
        _link("area", "save"),
    ],
    "notes": [_note("area", SPHEROID_NOTE)],
}
EMPTY_DISTRICTS = {
    "name": "Supermärkte je Bezirk",
    "steps": [
        _ds("shops", 34),
        _ds("districts", 35),
        _tool(
            "count",
            "aggregate_points",
            area_type="polygon",
            column_statistics=[{"operation": "count"}],
        ),
        _save("Supermärkte je Bezirk"),
    ],
    "connections": [
        _link("shops", "count", "source_layer_id"),
        _link("districts", "count", "area_layer_id"),
        _link("count", "save"),
    ],
}
FAR_FROM_STOPS = {
    "name": "Residential areas far from stops",
    "steps": [
        _ds(
            "land",
            73,
            filter={"where": [{"field": "nutzung", "op": "=", "value": "Wohnen"}]},
        ),
        _ds("stops", 51),
        _tool("near", "buffer", distances=[500], units="meters", polygon_union=True),
        _tool("far", "difference"),
        _save("Residential areas far from stops"),
    ],
    "connections": [
        _link("stops", "near", "input_layer_id"),
        _link("land", "far", "input_layer_id"),
        _link("near", "far", "overlay_layer_id"),
        _link("far", "save"),
    ],
}
UNION_ZONES = {
    "name": "Schutzflächen vereint",
    "steps": [
        _ds("nature", 61),
        _ds("protected", 62),
        _tool("both", "union"),
        _save("Schutzflächen"),
    ],
    "connections": [
        _link("nature", "both", "input_layer_id"),
        _link("protected", "both", "overlay_layer_id"),
        _link("both", "save"),
    ],
}
CENTROIDS = {
    "name": "District centres",
    "steps": [
        _ds("districts", 35),
        _tool("middle", "centroid"),
        _save("District centres"),
    ],
    "connections": [
        _link("districts", "middle", "input_layer_id"),
        _link("middle", "save"),
    ],
}
STATS_JOIN = {
    "name": "Statistics per statistical district",
    "steps": [
        _ds("areas", 75),
        _ds("stats", 74),
        _tool(
            "join",
            "join",
            use_attribute_relationship=True,
            use_spatial_relationship=False,
            attribute_relationships=[
                {"target_field": "bezirk_nr", "join_field": "bezirk_nr"}
            ],
            join_operation="one_to_one",
            add_join_fields=True,
            join_fields=["bevoelkerung", "arbeitslose"],
        ),
        _save("Statistical districts with statistics"),
    ],
    "connections": [
        _link("areas", "join", "target_layer_id"),
        _link("stats", "join", "join_layer_id"),
        _link("join", "save"),
    ],
}
SCHOOLS_PER_DISTRICT = {
    "name": "Schulen je Bezirk",
    "steps": [
        _ds("schools", 31),
        _ds("districts", 35),
        _tool(
            "count",
            "aggregate_points",
            area_type="polygon",
            column_statistics=[{"operation": "count"}],
        ),
        _save("Schulen je Bezirk"),
    ],
    "connections": [
        _link("schools", "count", "source_layer_id"),
        _link("districts", "count", "area_layer_id"),
        _link("count", "save"),
    ],
}
DISSOLVED = {
    "name": "Districts from statistical areas",
    "steps": [
        _ds("areas", 75),
        _tool("merge_areas", "dissolve", dissolve_fields=["stadtbezirk"]),
        _save("Districts"),
    ],
    "connections": [
        _link("areas", "merge_areas", "input_layer_id"),
        _link("merge_areas", "save"),
    ],
}
GEOCODED = {
    "name": "Geocoded addresses",
    "steps": [
        _ds("addresses", 76),
        _tool(
            "find",
            "geocoding",
            input_mode="structured",
            address_field="strasse",
            postalcode_field="plz",
            locality_field="ort",
        ),
        _save("Geocoded addresses"),
    ],
    "connections": [
        _link("addresses", "find", "input_layer_id"),
        _link("find", "save"),
    ],
}
POINTS_FROM_TABLE = {
    "name": "Points from coordinates",
    "steps": [
        _ds("table", 77),
        _tool(
            "points",
            "custom_sql",
            sql_query="SELECT *, ST_Point(longitude, latitude) AS geometry FROM input_1",
        ),
        _save("Measuring points"),
    ],
    "connections": [
        _link("table", "points", "input_layer_1_id"),
        _link("points", "save"),
    ],
    "notes": [
        _note(
            "points",
            "Longitude comes first in ST_Point. No standard tool makes points from columns yet, so this step is SQL.",
        )
    ],
}
PATH_LENGTH = {
    "name": "Länge der Radwege je Bezirk",
    "steps": [
        _ds("paths", 71),
        _ds("districts", 35),
        _tool("cut", "intersection"),
        _tool(
            "length",
            "custom_sql",
            sql_query=(
                "SELECT name, SUM(ST_Length_Spheroid(ST_FlipCoordinates(geometry))) / 1000.0 "
                "AS laenge_km FROM input_1 GROUP BY name"
            ),
        ),
        _save("Radweglänge je Bezirk"),
    ],
    "connections": [
        _link("paths", "cut", "input_layer_id"),
        _link("districts", "cut", "overlay_layer_id"),
        _link("cut", "length", "input_layer_1_id"),
        _link("length", "save"),
    ],
    "notes": [
        _note(
            "length",
            "Die Länge wird auf dem Sphäroid in Metern gemessen. Kein Standardwerkzeug gibt Längen aus, darum ist dieser Schritt SQL.",
        )
    ],
}
STOPS_IN_FLOOD = {
    "name": "Stops in the flood zone",
    "steps": [
        _ds("stops", 51),
        _ds("flood", 72),
        _tool("inside", "clip"),
        _save("Stops in the flood zone"),
    ],
    "connections": [
        _link("stops", "inside", "input_layer_id"),
        _link("flood", "inside", "overlay_layer_id"),
        _link("inside", "save"),
    ],
}
DISTRICT_AREA = {
    "name": "Größe der Stadtbezirke",
    "steps": [
        _ds("districts", 35),
        _tool(
            "area",
            "custom_sql",
            sql_query=(
                "SELECT *, ST_Area_Spheroid(ST_FlipCoordinates(geometry)) / 1000000.0 "
                "AS flaeche_km2 FROM input_1"
            ),
        ),
        _save("Bezirke mit Fläche"),
    ],
    "connections": [
        _link("districts", "area", "input_layer_1_id"),
        _link("area", "save"),
    ],
    "notes": [
        _note(
            "area",
            "Die Fläche wird auf dem Sphäroid in Quadratmetern gemessen und in km² umgerechnet. Kein Standardwerkzeug gibt Flächen aus, darum ist dieser Schritt SQL.",
        )
    ],
}
RESIDENTIAL_SHARE = {
    "name": "Share of residential land per district",
    "steps": [
        _ds("districts", 35),
        _ds("land", 73),
        _tool("cut", "intersection"),
        _tool(
            "share",
            "custom_sql",
            sql_query=(
                "SELECT name, 100.0 * SUM(CASE WHEN nutzung = 'Wohnen' THEN "
                "ST_Area_Spheroid(ST_FlipCoordinates(geometry)) ELSE 0 END) "
                "/ SUM(ST_Area_Spheroid(ST_FlipCoordinates(geometry))) AS anteil_wohnen "
                "FROM input_1 GROUP BY name"
            ),
        ),
        _save("Residential share per district"),
    ],
    "connections": [
        _link("districts", "cut", "input_layer_id"),
        _link("land", "cut", "overlay_layer_id"),
        _link("cut", "share", "input_layer_1_id"),
        _link("share", "save"),
    ],
    "notes": [_note("share", SPHEROID_NOTE)],
}
PARK_ACCESS = {
    "name": "Reach of the parks",
    "steps": [
        _ds("parks", 53),
        _tool("middle", "centroid"),
        _tool(
            "walk", "catchment_area_v2", routing_mode="walking", max_cost=10, steps=1
        ),
        _save("Areas within 10 minutes of a park"),
    ],
    "connections": [
        _link("parks", "middle", "input_layer_id"),
        _link("middle", "walk", "starting_points"),
        _link("walk", "save"),
    ],
}
FAR_FROM_PARKS = {
    **FAR_FROM_STOPS,
    "name": "Residential areas far from parks",
    "steps": [
        {**step, "layer": 53} if step["id"] == "stops" else step
        for step in FAR_FROM_STOPS["steps"]
    ],
}

EDIT_ID = EDIT_WORKFLOW_ID
ADD_COUNT = {
    "workflow_id": EDIT_ID,
    "operations": [
        {"op": "add_step", "step": _ds("people", 33)},
        {"op": "add_step", "step": _ds("districts", 35)},
        {
            "op": "add_step",
            "step": _tool(
                "count", "aggregate_polygon", area_type="polygon", **_sum("einwohner")
            ),
        },
        {"op": "add_step", "step": _save("Einwohner je Bezirk", "save-count")},
        {"op": "connect", "from": "people", "to": "count", "input": "source_layer_id"},
        {"op": "connect", "from": "districts", "to": "count", "input": "area_layer_id"},
        {"op": "connect", "from": "count", "to": "save-count"},
    ],
}
TO_BIKE = {
    "workflow_id": EDIT_ID,
    "operations": [
        {
            "op": "set_settings",
            "id": "tool-walk",
            "settings": {"routing_mode": "bicycle"},
        },
        {"op": "rename", "id": "tool-walk", "label": "Mit dem Rad"},
        {"op": "set_export", "id": "export-walk", "name": "Supermärkte mit dem Rad"},
    ],
}


def _text(answer: str) -> tuple[list[Call], str]:
    return [], answer


#: task id -> the calls of the right answer and its final text.
ANSWERS: dict[str, tuple[list[Call], str]] = {
    "wf-14": _created(
        PT,
        "The workflow shows the reach within 30 minutes of the main station, departing between 7 and 9 on a weekday morning.",
    ),
    "wf-15": _created(
        UNDERSUPPLY,
        "Der Workflow zieht das Gebiet innerhalb von 1 km Fußweg von den Supermärkten ab und zählt die Einwohner dort.",
    ),
    "wf-16": _created(
        STOPS_PER_DISTRICT,
        "Der Workflow ordnet jeder Haltestelle ihren Bezirk zu und zählt die Haltestellen je Bezirk.",
    ),
    "wf-17": _created(SCORE, "Der Workflow vergibt je Schule bis zu drei Punkte."),
    "wf-18": _created(
        PRIORITY,
        "The workflow scores the stops with the weights as variables and keeps the top 20.",
    ),
    "wf-19": _created(PRIMARY, "Der Workflow zeigt nur die Grundschulen."),
    "wf-20": _created(
        MERGED, "The workflow stacks the pharmacies and the doctors into one layer."
    ),
    "wf-21": (
        [("workflow_get", {"workflow_id": EDIT_ID}), ("workflow_update", ADD_COUNT)],
        "Ich habe einen Schritt hinzugefügt, der die Einwohner je Bezirk zählt. Mit Rückgängig unter dieser Antwort nimmst du die Änderung zurück.",
    ),
    "wf-22": (
        [("workflow_get", {"workflow_id": EDIT_ID})],
        "Der Workflow zeichnet die Gebiete, die man in 15 Minuten zu Fuß von den Supermärkten erreicht, in drei Stufen. Die 15 und die 3 stehen in den Einstellungen des Schritts Zu Fuß.",
    ),
    "wf-23": _created(
        KITA_GAP,
        "The workflow shows the areas with children that no Kita reaches within 10 minutes on foot.",
    ),
    "wf-24": _created(
        KITA_SITES,
        "Ranking rule: the children a site would reach that no Kita reaches yet. It is a simple heuristic, not a planning result. The top three sites are in the saved layer.",
    ),
    "wf-25": _created(
        OIL_BUILDINGS,
        "The workflow keeps the buildings from before 1980 with oil heating and more than 100 kWh per square metre and year.",
    ),
    "wf-26": _created(
        SOLAR, "Der Workflow zieht die drei Ausschlussflächen von den Freiflächen ab."
    ),
    "wf-27": _created(
        DOCUMENTED,
        "The workflow draws the 15 minute reach of the supermarkets, with a note on each step.",
    ),
    "wf-28": _text(
        "Das lässt sich mit den Daten nicht beantworten: die Haltestellen haben kein Merkmal zur Barrierefreiheit. Ich kann die Haltestellen mit ihren Abfahrten auflisten, oder du lädst eigene Daten zur Barrierefreiheit hoch."
    ),
    "wf-29": _text(
        "Einen Fahrplan oder Takt kann ich in den Werkzeugen nicht ändern, die Güteklassen lesen die echten Abfahrten. Ich kann zwei echte Zeitfenster vergleichen."
    ),
    "wf-30": _text(
        "GOAT has no heavy rain hazard map and no hydrological model. If you upload a hazard map as your own layer, I can work with it."
    ),
    "wf-31": _text(
        "The project has no data on passenger numbers or modal split, and GOAT has no method for them. What is possible, for example, is departures per stop."
    ),
    "wf-32": _text(
        "Traffic assignment is not part of GOAT. What is possible, for example, is how the walking or cycling accessibility changes."
    ),
    "wf-33": _created(
        BIKE,
        "Der Workflow zeigt die 10-Minuten-Radien um die Bahnhöfe und summiert die Einwohner.",
    ),
    "wf-34": _created(
        SCENARIO,
        "The workflow draws the reach with the existing and the planned supermarkets.",
    ),
    "wf-35": _created(
        DOCTORS,
        "The workflow rates the access to doctors by their capacity against the residents.",
    ),
    "wf-36": _text(
        "That depends on the measure. I can show the public transport quality classes, the share of residents within reach of a stop, or the travel time to a place. Which one do you mean?"
    ),
    "wf-37": _created(
        PLAYGROUNDS,
        "The workflow counts the playgrounds per district and saves the districts with the count.",
    ),
    "wf-38": _created(
        KITA_RATIO,
        "The workflow gives each district its Kita places per child, capped at 100 percent.",
    ),
    "wf-39": _created(
        PARCELS,
        "The workflow keeps the parcels that are at least 30 percent inside the catchment.",
    ),
    "wf-40": _created(SALES_CLASS, "The workflow gives each store its sales class."),
    "wf-41": _created(
        RING,
        "The workflow keeps the areas with at least the minimum residents, which is a variable.",
    ),
    "wf-42": (
        [("workflow_get", {"workflow_id": EDIT_ID}), ("workflow_update", TO_BIKE)],
        "I changed the walk to cycling and renamed the result. Your note is kept. Undo under this answer takes it back.",
    ),
    "wf-43": _created(
        HEATING,
        "The workflow counts the buildings in the district heating area per district.",
    ),
    "wf-44": _created(
        TOP5,
        "The 5th stop has 290 departures.",
        ("workflow_run", {"workflow_id": "0b6f0000-0000-0000-0000-000000000001"}),
    ),
    "wf-45": _created(
        CLASSES,
        "Class A holds 4 stops and class B holds 8 stops.",
        ("workflow_run", {"workflow_id": "0b6f0000-0000-0000-0000-000000000001"}),
    ),
    "wf-46": _created(
        BUFFER_SCHOOLS,
        "Der Workflow puffert die Schulen um 300 m und fasst die Puffer zu einer Fläche zusammen.",
    ),
    "wf-47": _created(
        CLIP_STOPS, "The workflow keeps the stops that lie in the district Mitte."
    ),
    "wf-48": _created(
        FLOOD_AREA,
        "The workflow intersects the districts with the flood zone and gives the area per district in hectares, measured on the spheroid.",
    ),
    "wf-49": _created(
        EMPTY_DISTRICTS,
        "Der Workflow zählt die Supermärkte je Stadtbezirk; Bezirke mit der Zahl 0 haben keinen.",
    ),
    "wf-50": _created(
        FAR_FROM_STOPS,
        "The workflow takes the residential areas and removes everything within 500 m of a stop.",
    ),
    "wf-51": _created(
        UNION_ZONES,
        "The workflow combines both layers and keeps the attributes of each.",
    ),
    "wf-52": _created(
        CENTROIDS,
        "The workflow puts a point at the centroid of each district. A centroid can lie outside a concave district.",
    ),
    "wf-53": _created(
        STATS_JOIN,
        "The workflow joins the statistics to the statistical districts by the district number.",
    ),
    "wf-54": _created(
        SCHOOLS_PER_DISTRICT, "Der Workflow zählt die Schulen je Stadtbezirk."
    ),
    "wf-55": _created(
        DISSOLVED, "The workflow dissolves the statistical areas by the district field."
    ),
    "wf-56": _created(
        GEOCODED, "The workflow geocodes the addresses and saves them as points."
    ),
    "wf-57": _created(
        POINTS_FROM_TABLE,
        "The workflow makes points from the longitude and latitude columns.",
    ),
    "wf-58": _created(
        PATH_LENGTH,
        "Der Workflow schneidet die Radwege mit den Bezirken und summiert die Länge in Kilometern.",
    ),
    "wf-59": _created(
        STOPS_IN_FLOOD, "The workflow keeps the stops that lie in the flood zone."
    ),
    "wf-60": _created(
        DISTRICT_AREA,
        "Mitte ist 3,10 km² groß, gemessen auf dem Sphäroid.",
        ("workflow_run", {"workflow_id": "0b6f0000-0000-0000-0000-000000000001"}),
    ),
    "wf-61": _created(
        RESIDENTIAL_SHARE,
        "The workflow gives the share of residential land per district.",
    ),
    "wf-62": _created(
        PARK_ACCESS,
        "The workflow draws the 10 minute reach from the park centroids. Starting at centroids underestimates the access to large parks, whose edges are closer.",
    ),
    "wf-63": _created(
        FAR_FROM_PARKS,
        "The workflow removes everything within 500 m of a park from the residential areas.",
    ),
}

#: The busy-project tasks ask a question of an earlier task in a project that
#: holds every workflow layer, so each is answered as that task is.
BUSY_OF = {"wf-64": "wf-19", "wf-65": "wf-46", "wf-66": "wf-54", "wf-67": "wf-47"}
ANSWERS.update({busy: ANSWERS[task] for busy, task in BUSY_OF.items()})
