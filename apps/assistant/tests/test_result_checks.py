"""The plausibility check of a finished run's saved layers
(``assistant.workflows.result_checks``)."""

from assistant.workflows.result_checks import (
    MAX_CHECKS,
    FieldRange,
    RunCheck,
    check_run,
)


def codes(found: list[RunCheck]) -> list[str]:
    return [c.code for c in found]


def test_a_clean_run_has_no_findings() -> None:
    ranges = {"Share": {"share_pct": FieldRange(25, 0, 61.2, 99.4)}}
    assert check_run([("Count", 25, "done")], [("Share", 25)], ranges) == []


def test_an_empty_result_and_an_empty_step_are_named() -> None:
    found = check_run(
        [("Supermarkets in the district", 0, "done"), ("Saved", 0, "done")],
        [("Saved", 0)],
        {},
    )
    assert codes(found) == ["empty_result", "empty_step"]
    assert "'Supermarkets in the district'" in found[1].message


def test_a_field_without_values_is_not_zero() -> None:
    found = check_run(
        [], [("Join", 12)], {"Join": {"rent": FieldRange(12, 12, None, None)}}
    )
    assert codes(found) == ["no_values"]
    assert "Do not report it as zero" in found[0].message


def test_mostly_missing_values_are_counted() -> None:
    found = check_run(
        [], [("Join", 10)], {"Join": {"rent": FieldRange(10, 7, 3.0, 9.0)}}
    )
    assert codes(found) == ["mostly_missing"]


def test_a_share_above_100_or_below_0_is_doubted() -> None:
    for low, high in ((12.0, 140.0), (-3.0, 80.0)):
        found = check_run(
            [],
            [("Share", 25)],
            {"Share": {"anteil_erreicht": FieldRange(25, 0, low, high)}},
        )
        assert codes(found) == ["share_out_of_range"]
    # Up to 100 exactly is a share, and a field that is no share may pass 100.
    assert not check_run(
        [], [("S", 2)], {"S": {"share_pct": FieldRange(2, 0, 50.0, 100.0)}}
    )
    assert not check_run(
        [], [("S", 2)], {"S": {"minutes": FieldRange(2, 0, 3.0, 140.0)}}
    )


def test_a_negative_count_is_named() -> None:
    found = check_run(
        [], [("C", 4)], {"C": {"residents_reached": FieldRange(4, 0, -2.0, 9.0)}}
    )
    assert codes(found) == ["negative_count"]


def test_every_row_at_one_value_says_a_ranking_says_nothing() -> None:
    found = check_run(
        [], [("Fire", 25)], {"Fire": {"share_pct": FieldRange(25, 0, 100.0, 100.0)}}
    )
    assert codes(found) == ["one_value"]
    # One row is no ranking.
    assert not check_run(
        [], [("One", 1)], {"One": {"share_pct": FieldRange(1, 0, 40.0, 40.0)}}
    )


def test_the_findings_are_capped() -> None:
    ranges = {"L": {f"f{i}_pct": FieldRange(5, 5, None, None) for i in range(10)}}
    assert len(check_run([], [("L", 5)], ranges)) == MAX_CHECKS


def test_the_places_a_question_is_about_are_named_for_the_map() -> None:
    """The layers feeding a tool as destinations or start points stay on the
    map as small dots: named from the workflow, not guessed from the question."""
    from assistant.workflows.runs import compose_note, place_layers

    config = {
        "nodes": [
            {
                "id": "d1",
                "type": "dataset",
                "data": {"type": "dataset", "projectLayerId": 7, "label": "Stations"},
            },
            {
                "id": "d2",
                "type": "dataset",
                "data": {"type": "dataset", "projectLayerId": 8, "label": "Residents"},
            },
            {
                "id": "t1",
                "type": "tool",
                "data": {"type": "tool", "processId": "heatmap_closest_average"},
            },
        ],
        "edges": [
            {"source": "d1", "target": "t1", "targetHandle": "opportunity_layer_1_id"},
            {"source": "d2", "target": "t1", "targetHandle": "reference_area_layer_id"},
        ],
    }
    places = place_layers(config)
    assert [(p.layer_project_id, p.label, p.filter_change) for p in places] == [
        (7, "Stations", None)
    ]
    note = compose_note(places)
    assert "'Stations' (layer_project_id 7)" in note
    assert "the gaps are the focus" in note
    assert "one is visible at a time" in note
    assert "small dots" not in compose_note([])


def _place_config(step_filter: dict) -> dict:
    return {
        "nodes": [
            {
                "id": "d1",
                "type": "dataset",
                "data": {
                    "type": "dataset",
                    "projectLayerId": 7,
                    "label": "Kitas\n  in Munich",
                    "filter": step_filter,
                },
            },
            {"id": "t1", "type": "tool", "data": {"type": "tool"}},
        ],
        "edges": [
            {"source": "d1", "target": "t1", "targetHandle": "starting_points_layer_id"}
        ],
    }


def test_a_place_is_filtered_on_the_map_as_its_step_filtered_it() -> None:
    """The draft's rows and region come back as a map_update filter
    operation the map tool accepts, so the dots show what the run used."""
    from assistant.maps.operations import FilterLayer
    from assistant.workflows.draft import (
        Condition,
        DatasetStep,
        Region,
        StepFilter,
        dataset_filter,
    )
    from assistant.workflows.runs import compose_note, place_layers

    step = DatasetStep(
        id="kitas",
        kind="dataset",
        layer=7,
        filter=StepFilter(
            area="DE212",
            where=[
                Condition(field="kind", op="in", value=["kita", "krippe"]),
                Condition(field="places", op=">=", value=20),
            ],
        ),
    )
    region = Region(
        nuts_id="DE212",
        name="München",
        geometry={
            "type": "Polygon",
            "coordinates": [[[11, 48], [12, 48], [12, 49], [11, 48]]],
        },
    )
    stored = dataset_filter(step, {"DE212": region})
    assert stored is not None
    [place] = place_layers(_place_config(stored))
    assert place.label == "Kitas in Munich"
    assert place.filter_change == {
        "rows": [
            {"do": "clear"},
            {
                "do": "add",
                "conditions": [
                    {"field": "kind", "op": "in", "value": ["kita", "krippe"]},
                    {"field": "places", "op": ">=", "value": 20},
                ],
            },
            {"do": "set_match", "match": "all"},
        ],
        "area": {"regions": ["DE212"]},
    }
    FilterLayer.model_validate(
        {"op": "filter", "layer_project_id": 7, **place.filter_change}
    )
    note = compose_note([place])
    assert 'map_update {"op":"filter","layer_project_id":7,' in note


def test_a_place_filtered_by_another_layer_keeps_that_layer_as_its_area() -> None:
    from assistant.maps.operations import FilterLayer
    from assistant.workflows.draft import (
        AreaLayer,
        Condition,
        DatasetStep,
        ProjectLayer,
        StepFilter,
        dataset_filter,
    )
    from assistant.workflows.runs import place_layers

    step = DatasetStep(
        id="stops",
        kind="dataset",
        layer=7,
        filter=StepFilter(
            area_layer=AreaLayer(
                layer=3, where=[Condition(field="name", op="=", value="Köln")]
            )
        ),
    )
    layers = {
        3: ProjectLayer(3, "l-3", "Stadtgrenze", "feature", "polygon"),
        7: ProjectLayer(7, "l-7", "Stops", "feature", "point"),
    }
    stored = dataset_filter(step, {}, layers=layers)
    [place] = place_layers(_place_config(stored or {}))
    assert place.filter_change == {
        "rows": [{"do": "clear"}, {"do": "set_match", "match": "all"}],
        "area": {
            "features_of": {
                "layer_project_id": 3,
                "filter": {
                    "match": "all",
                    "conditions": [{"field": "name", "op": "=", "value": "Köln"}],
                },
            }
        },
    }
    FilterLayer.model_validate(
        {"op": "filter", "layer_project_id": 7, **(place.filter_change or {})}
    )


def test_a_filter_the_map_cannot_hold_is_named_not_copied() -> None:
    """A drawn shape or a comparison the map filter lacks is not translated
    half: the note says the layer shows more than the run used."""
    from assistant.workflows.runs import compose_note, place_layers

    drawn = {
        "op": "and",
        "expressions": [
            {
                "id": "x",
                "type": "spatial",
                "attribute": "geom",
                "expression": "s_intersects",
                "value": '{"type":"Polygon","coordinates":[]}',
            },
            {
                "id": "y",
                "type": "logical",
                "attribute": "a",
                "expression": "is",
                "value": 1,
            },
        ],
    }
    between = {
        "op": "and",
        "expressions": [
            {
                "id": "y",
                "type": "logical",
                "attribute": "a",
                "expression": "is_between",
                "value": [1, 2],
            }
        ],
    }
    for stored in (drawn, between):
        [place] = place_layers(_place_config(stored))
        assert place.filter_change is None and place.filtered
        assert "shows more than the run used" in compose_note([place])


def test_filters_the_map_would_read_otherwise_are_not_copied() -> None:
    """Review: a region matched with "or" beside rows, a layer and a shape in
    one area, a box, a day comparison, an unfinished row and one layer read
    with two filters each give no operation."""
    from assistant.workflows.runs import filter_change, place_layers

    def row(expression: str, value: object) -> dict:
        return {
            "id": "r",
            "type": "logical",
            "attribute": "a",
            "expression": expression,
            "value": value,
        }

    region = {
        "id": "x",
        "type": "spatial",
        "attribute": "geom",
        "expression": "s_intersects",
        "value": '{"type":"Polygon","coordinates":[],"properties":{"nuts_id":"DE212"}}',
    }
    assert filter_change({"op": "and", "expressions": [region, row("is", 1)]})
    assert filter_change({"op": "or", "expressions": [region, row("is", 1)]}) is None
    both = {
        "id": "area",
        "type": "spatial",
        "attribute": "geom",
        "expression": "s_intersects",
        "value": region["value"],
        "layers": [{"projectLayerId": 3}],
    }
    assert filter_change({"op": "and", "expressions": [both]}) is None
    box = {
        **region,
        "value": '{"type":"Polygon","coordinates":[],"properties":{"label":"M (bounding box)"}}',
    }
    assert filter_change({"op": "and", "expressions": [box]}) is None
    assert (
        filter_change({"op": "and", "expressions": [row("is_on", "2026-01-01")]})
        is None
    )
    assert filter_change({"op": "and", "expressions": [row("is", None)]}) is None
    assert filter_change({"op": "and", "expressions": [row("includes", "x")]}) is None
    many = [row("is", n) for n in range(11)]
    assert filter_change({"op": "and", "expressions": many}) is None

    config = _place_config({"op": "and", "expressions": [row("is", 1)]})
    second = {**config["nodes"][0], "id": "d2"}
    second["data"] = {
        **second["data"],
        "filter": {"op": "and", "expressions": [row("is", 2)]},
    }
    config["nodes"].append(second)
    config["edges"].append(
        {"source": "d2", "target": "t1", "targetHandle": "opportunity_layer_1_id"}
    )
    [place] = place_layers(config)
    # One condition each: the map keeps what either step kept.
    assert place.filter_change == {
        "rows": [
            {"do": "clear"},
            {
                "do": "add",
                "conditions": [
                    {"field": "a", "op": "=", "value": 1},
                    {"field": "a", "op": "=", "value": 2},
                ],
            },
            {"do": "set_match", "match": "any"},
        ],
        "area": "clear",
    }
    two = {"op": "and", "expressions": [row("is", 2), row("is_not", 3)]}
    second["data"] = {**second["data"], "filter": two}
    [place] = place_layers(config)
    assert place.filter_change is None and place.filtered


def test_places_merged_before_the_tool_are_followed_upstream() -> None:
    """Berlin: metro and rail stations, each a dataset step with its own
    filter, merged and then the heatmap's destinations; the note named no
    place and the stations were hidden."""
    from assistant.workflows.runs import place_layers

    def step(node_id: str, value: str) -> dict:
        return {
            "id": node_id,
            "type": "dataset",
            "data": {
                "type": "dataset",
                "projectLayerId": 9,
                "label": "Stations",
                "filter": {
                    "op": "and",
                    "expressions": [
                        {
                            "id": "r",
                            "type": "logical",
                            "attribute": "category",
                            "expression": "is",
                            "value": value,
                        }
                    ],
                },
            },
        }

    config = {
        "nodes": [
            step("metro", "metro"),
            step("rail", "rail"),
            {
                "id": "census",
                "type": "dataset",
                "data": {"type": "dataset", "projectLayerId": 4},
            },
            {"id": "merge", "type": "tool", "data": {"type": "tool"}},
            {"id": "heat", "type": "tool", "data": {"type": "tool"}},
        ],
        "edges": [
            {"source": "metro", "target": "merge", "targetHandle": "input_path_1"},
            {"source": "rail", "target": "merge", "targetHandle": "input_path_2"},
            {
                "source": "merge",
                "target": "heat",
                "targetHandle": "opportunity_layer_1_id",
            },
            {
                "source": "census",
                "target": "heat",
                "targetHandle": "reference_area_layer_id",
            },
        ],
    }
    [place] = place_layers(config)
    assert place.layer_project_id == 9
    assert place.filter_change is not None
    assert place.filter_change["rows"][1]["conditions"] == [
        {"field": "category", "op": "=", "value": "metro"},
        {"field": "category", "op": "=", "value": "rail"},
    ]
    assert place.filter_change["rows"][2] == {"do": "set_match", "match": "any"}


def _stations(steps: dict[str, str | None], through: str = "merge") -> dict:
    """Station dataset steps (each with a category filter, or none) merged,
    or passed through another tool, into a heatmap's destinations."""
    nodes: list[dict] = []
    edges: list[dict] = []
    for n, (node_id, value) in enumerate(steps.items(), start=1):
        data: dict = {"type": "dataset", "projectLayerId": 9, "label": "Stations"}
        if value is not None:
            data["filter"] = {
                "op": "and",
                "expressions": [
                    {
                        "id": "r",
                        "type": "logical",
                        "attribute": "category",
                        "expression": "is",
                        "value": value,
                    }
                ],
            }
        nodes.append({"id": node_id, "type": "dataset", "data": data})
        edges.append(
            {"source": node_id, "target": "mid", "targetHandle": f"input_path_{n}"}
        )
    nodes.append(
        {"id": "mid", "type": "tool", "data": {"type": "tool", "processId": through}}
    )
    nodes.append({"id": "heat", "type": "tool", "data": {"type": "tool"}})
    edges.append(
        {"source": "mid", "target": "heat", "targetHandle": "opportunity_layer_1_id"}
    )
    return {"nodes": nodes, "edges": edges}


def test_three_station_types_merged_keep_one_filter_of_all_three() -> None:
    """Review: a third step lost the combined filter."""
    from assistant.workflows.runs import place_layers

    [place] = place_layers(_stations({"a": "metro", "b": "rail", "c": "tram"}))
    assert place.filter_change is not None
    assert [c["value"] for c in place.filter_change["rows"][1]["conditions"]] == [
        "metro",
        "rail",
        "tram",
    ]


def test_a_layer_read_whole_by_one_step_needs_no_filter() -> None:
    from assistant.workflows.runs import place_layers

    [place] = place_layers(_stations({"a": None, "b": "rail"}))
    assert place.filter_change is None and not place.filtered


def test_places_are_not_followed_through_a_step_that_cuts_them() -> None:
    """A clip or custom SQL step changes which features come out: its
    inputs are not the places the run used."""
    from assistant.workflows.runs import place_layers

    assert place_layers(_stations({"a": "metro"}, through="clip")) == []
    assert place_layers(_stations({"a": "metro"}, through="custom_sql")) == []
