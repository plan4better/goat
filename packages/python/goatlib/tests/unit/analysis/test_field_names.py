"""The naming rule for fields carried from a second layer."""

from goatlib.analysis.core.field_names import numbered_names


def test_free_names_stay_as_they_are() -> None:
    assert numbered_names(["id"], ["name", "pop"]) == ["name", "pop"]


def test_a_taken_name_gets_the_suffix_2() -> None:
    assert numbered_names(["id", "name"], ["name", "pop"]) == ["name_2", "pop"]


def test_the_suffix_counts_up_past_taken_names() -> None:
    assert numbered_names(["name", "name_2"], ["name"]) == ["name_3"]


def test_carried_names_clash_among_themselves() -> None:
    assert numbered_names([], ["a", "a", "a"]) == ["a", "a_2", "a_3"]


def test_names_clash_regardless_of_case() -> None:
    assert numbered_names(["Name"], ["name"]) == ["name_2"]


def test_the_prefix_goes_before_every_name() -> None:
    assert numbered_names(["id"], ["id", "pop"], prefix="o_") == ["o_id", "o_pop"]


def test_a_prefixed_name_that_is_taken_is_numbered() -> None:
    assert numbered_names(["o_id"], ["id"], prefix="o_") == ["o_id_2"]
