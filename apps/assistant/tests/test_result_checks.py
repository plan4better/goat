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
    assert place_layers(config) == [(7, "Stations")]
    note = compose_note(place_layers(config))
    assert "'Stations' (layer_project_id 7)" in note
    assert "the gaps are the focus" in note
    assert "small dots" not in compose_note([])
