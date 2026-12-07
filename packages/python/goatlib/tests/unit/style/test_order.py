"""Ordered categories: ranks from the values, the server's order, the checks."""

from typing import Any

from goatlib.style.check import check_document
from goatlib.style.colors import sample_colors
from goatlib.style.compute import apply_computed
from goatlib.style.house_check import MapLayer, house_issues
from goatlib.style.order import class_ranks, ranked_order


def compute(doc: dict, stats: dict, geometry: str = "polygon") -> tuple[dict, Any]:
    return apply_computed(doc, stats, geometry=geometry, fingerprint="f", at="t")


def check_style(doc: dict) -> list:
    return check_document(doc, None, "polygon")


def test_letters_roman_numerals_and_whole_numbers_are_ranks() -> None:
    assert class_ranks(["F", "A", "C"]) == [6, 1, 3]
    assert class_ranks(["III", "I", "VII"]) == [3, 1, 7]
    assert class_ranks([3, "1", 2.0]) == [3, 1, 2]
    assert ranked_order(["F", None, "A", "C"]) == ["A", "C", "F"]


def test_names_and_too_few_values_are_no_ranks() -> None:
    assert class_ranks(["school", "park", "pool"]) is None
    assert class_ranks(["A", "B"]) is None
    assert class_ranks(["A", "BB", "C"]) is None
    assert class_ranks([True, False, True]) is None
    # Codes spread wide are no order (review): land use, compass points.
    assert class_ranks([11, 12, 31]) is None
    assert class_ranks(["N", "S", "W"]) is None
    # Text that only looks like a number does not crash.
    assert class_ranks(["²", "--5", "3"]) is None


def _categories(count: int, **extra: object) -> dict:
    return {
        "version": "1.0.0",
        "kind": "vector",
        "classify": [
            {"id": "q", "field": "q", "method": "categories", "count": count, **extra}
        ],
    }


def test_the_server_lists_ordered_classes_in_their_order() -> None:
    """Listed by frequency, A to F read as A, F, E, C, D, B (a result on the
    Cologne map); in their order, the palette follows them."""
    top = [("A", 90), ("F", 60), ("E", 40), ("C", 30), ("D", 20), ("B", 10)]
    out, _ = compute(
        _categories(6, palette="colorbrewer:Greens", reverse=True),
        {("top", "q", "6"): top},
        "polygon",
    )
    classes = out["classify"][0]["classes"]
    assert [k["values"] for k in classes] == [[v] for v in "ABCDEF"]
    assert [k["fill"]["color"] for k in classes] == sample_colors(
        "colorbrewer:Greens", 6, reverse=True
    )
    names = [("school", 9), ("park", 5), ("pool", 2)]
    out, _ = compute(_categories(3), {("top", "q", "3"): names}, "polygon")
    listed = [k["values"] for k in out["classify"][0]["classes"]]
    assert listed == [["school"], ["park"], ["pool"]]


def _classified(values: list[str], palette: str) -> dict:
    doc = _categories(len(values), palette=palette)
    doc["classify"][0]["classes"] = [
        {"id": f"c{i}", "values": [v]} for i, v in enumerate(values)
    ]
    return doc


def test_ordered_classes_may_take_an_ordered_palette() -> None:
    ordered = check_style(_classified(["A", "B", "C"], "colorbrewer:Blues"))
    assert "palette_kind_mismatch" not in {i.code for i in ordered}
    names = check_style(_classified(["school", "park", "pool"], "colorbrewer:Blues"))
    assert "palette_kind_mismatch" in {i.code for i in names}


def _layer(doc: dict) -> list[MapLayer]:
    doc.setdefault("symbol", {"fill": {"color": "#fd8d3c", "opacity": 0.7}})
    return [MapLayer(1, "Classes", "polygon", True, doc)]


def test_ordered_classes_out_of_order_or_in_unrelated_colours_are_named() -> None:
    doc = _classified(["A", "F", "C"], "colorbrewer:Paired")
    [issue] = [
        i for i in house_issues(1, _layer(doc)) if i.code == "ordered_categories"
    ]
    assert "not listed in their order" in issue.message
    assert "unrelated colours" in issue.message
    calm = _classified(["A", "C", "F"], "colorbrewer:Blues")
    assert "ordered_categories" not in {i.code for i in house_issues(1, _layer(calm))}


def test_a_tools_classes_point_to_their_standard_colours() -> None:
    doc = _classified(["A", "B", "C"], "colorbrewer:Paired")
    doc["classify"][0]["field"] = "pt_class_label"
    for k, color in zip(
        doc["classify"][0]["classes"], ["#a6cee3", "#1f78b4", "#b2df8a"]
    ):
        k["fill"] = {"color": color}
    [issue] = [i for i in house_issues(1, _layer(doc)) if i.code == "standard_colors"]
    assert "A #199741" in issue.message and "ÖV-Güteklassen" in issue.message
    for k, color in zip(
        doc["classify"][0]["classes"], ["#199741", "#8bcc62", "#dcf09e"]
    ):
        k["fill"] = {"color": color}
    assert "standard_colors" not in {i.code for i in house_issues(1, _layer(doc))}


def test_features_outside_every_class_in_the_base_colour_are_named() -> None:
    doc = _classified(["school", "park", "pool"], "colorbrewer:Set2")
    doc["classify"][0]["computed"] = {"no_data": True, "other": False}
    [issue] = [i for i in house_issues(1, _layer(doc)) if i.code == "unlabelled_rest"]
    assert "#fd8d3c" in issue.message and "/no_data" in issue.message
    doc["classify"][0]["no_data"] = {"name": "No value", "fill": {"color": "#bbbbbb"}}
    assert "unlabelled_rest" not in {i.code for i in house_issues(1, _layer(doc))}


def test_a_class_legend_text_written_as_its_label_names_the_key() -> None:
    """The model wrote a class's legend text into `label` (a text on the
    map): the error names `name`, so the next call is right."""
    from goatlib.style.context import DataContext
    from goatlib.style.validate import validate

    doc = {
        "version": "1.0.0",
        "kind": "vector",
        "symbol": {"fill": {"color": "#cccccc"}},
        "classify": [
            {
                "id": "s",
                "field": "share",
                "method": "manual",
                "classes": [
                    {"id": "c1", "to": 5, "label": "below 5 %"},
                    {"id": "c2", "from": 5, "label": {"name": "5 % and more"}},
                ],
            }
        ],
    }
    errors = [
        i.message
        for i in validate(doc, DataContext(kind="vector", geometry="polygon"))
        if i.level == "error"
    ]
    assert errors == [
        'A class\'s legend text is its "name" (/classify/s/classes/c1/name); '
        '"label" draws a text on the map.',
        'A class\'s legend text is its "name" (/classify/s/classes/c2/name); '
        '"label" draws a text on the map.',
    ]
