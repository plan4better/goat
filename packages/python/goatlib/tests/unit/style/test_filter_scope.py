"""Classes are computed over the features the layer's saved filter keeps, and
the filter they were computed with is stored (spec 12)."""

import copy

from goatlib.style.compute import Breaks, apply_computed
from goatlib.style.filter_scope import (
    FILTER_NONE,
    filter_changed_issues,
    filter_fingerprint,
)

CQL = {"op": "=", "args": [{"property": "kind"}, "school"]}
OTHER = {"op": "=", "args": [{"property": "kind"}, "park"]}

DOC = {
    "version": "1.0.0",
    "kind": "vector",
    "symbol": {"fill": {"color": "#cccccc"}},
    "classify": [
        {
            "id": "d",
            "field": "d",
            "method": "quantile",
            "count": 3,
            "palette": "colorbrewer:Blues",
        }
    ],
}
STATS = {("breaks", "d", "quantile", "3"): Breaks((10.0, 20.0), 1.0, 30.0, False)}


def computed(doc: dict, filter_hash: str | None = None) -> dict:
    out, _ = apply_computed(
        copy.deepcopy(doc),
        STATS,
        geometry="polygon",
        fingerprint="f",
        at="t",
        filter_hash=filter_hash,
    )
    return out


def test_the_fingerprint_does_not_depend_on_key_order() -> None:
    a = {"op": "and", "args": [CQL, OTHER]}
    b = {"args": [CQL, OTHER], "op": "and"}
    assert filter_fingerprint(a) == filter_fingerprint(b)
    assert filter_fingerprint(CQL) != filter_fingerprint(OTHER)
    assert filter_fingerprint(None) == FILTER_NONE
    assert len(filter_fingerprint(CQL)) == 12


def test_a_compute_without_a_filter_records_none_and_the_dataset_scope() -> None:
    c = computed(DOC, filter_fingerprint(None))["classify"][0]["computed"]
    assert (c["scope"], c["filter"]) == ("dataset", FILTER_NONE)


def test_a_compute_under_a_filter_records_its_fingerprint_and_the_filter_scope() -> (
    None
):
    h = filter_fingerprint(CQL)
    c = computed(DOC, h)["classify"][0]["computed"]
    assert (c["scope"], c["filter"]) == ("filter", h)


def test_without_a_filter_argument_nothing_new_is_recorded() -> None:
    c = computed(DOC)["classify"][0]["computed"]
    assert c["scope"] == "dataset" and "filter" not in c


def test_the_same_filter_gives_no_note() -> None:
    doc = computed(DOC, filter_fingerprint(CQL))
    assert filter_changed_issues(doc, filter_fingerprint(CQL)) == []


def test_a_changed_filter_gives_one_info_and_the_style_stays() -> None:
    doc = computed(DOC, filter_fingerprint(CQL))
    before = copy.deepcopy(doc)
    [issue] = filter_changed_issues(doc, filter_fingerprint(OTHER))
    assert (issue.level, issue.code, issue.path) == (
        "info",
        "filter_changed",
        "/classify/d",
    )
    assert "filter changed" in issue.message
    assert doc == before


def test_a_filter_added_or_removed_later_is_a_change() -> None:
    plain = computed(DOC, FILTER_NONE)
    assert [i.code for i in filter_changed_issues(plain, filter_fingerprint(CQL))] == [
        "filter_changed"
    ]
    filtered = computed(DOC, filter_fingerprint(CQL))
    assert [i.code for i in filter_changed_issues(filtered, FILTER_NONE)] == [
        "filter_changed"
    ]


def test_a_style_computed_before_filters_were_recorded_gives_no_note() -> None:
    legacy = computed(DOC)
    assert filter_changed_issues(legacy, filter_fingerprint(CQL)) == []


def test_manual_classes_are_never_reported() -> None:
    doc = computed(DOC, filter_fingerprint(CQL))
    doc["classify"][0]["method"] = "manual"
    assert filter_changed_issues(doc, filter_fingerprint(OTHER)) == []


def test_the_fingerprint_ignores_the_order_of_and_or_arguments_and_in_values() -> None:
    assert filter_fingerprint(
        {"op": "and", "args": [CQL, OTHER]}
    ) == filter_fingerprint({"op": "and", "args": [OTHER, CQL]})
    one = {"op": "in", "args": [{"property": "kind"}, ["a", "b", "c"]]}
    two = {"op": "in", "args": [{"property": "kind"}, ["c", "a", "b"]]}
    assert filter_fingerprint(one) == filter_fingerprint(two)
    nested_a = {"op": "or", "args": [{"op": "and", "args": [CQL, OTHER]}, one]}
    nested_b = {"op": "or", "args": [two, {"op": "and", "args": [OTHER, CQL]}]}
    assert filter_fingerprint(nested_a) == filter_fingerprint(nested_b)


def test_the_fingerprint_keeps_order_where_it_matters() -> None:
    lt = {"op": "<", "args": [{"property": "a"}, {"property": "b"}]}
    gt = {"op": "<", "args": [{"property": "b"}, {"property": "a"}]}
    assert filter_fingerprint(lt) != filter_fingerprint(gt)


def test_legacy_scope_is_a_style_with_computed_values_and_none_records_a_filter() -> (
    None
):
    from goatlib.style.filter_scope import is_legacy_scope

    assert not is_legacy_scope(DOC)
    legacy = computed(DOC)
    assert is_legacy_scope(legacy)
    assert not is_legacy_scope(computed(DOC, filter_fingerprint(CQL)))
    assert not is_legacy_scope(computed(DOC, filter_fingerprint(None)))
