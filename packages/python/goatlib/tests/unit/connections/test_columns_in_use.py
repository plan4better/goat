"""Which columns a JSON document names: the matching rule behind columns in use."""

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from goatlib.connections.columns_in_use import (
    ColumnPlace,
    PlaceKind,
    field_names_in,
    replaceable,
    rewrite_fields,
)
from goatlib.style.data_check import referenced_fields
from goatlib.style.parse import parse_for_write

pytestmark = pytest.mark.unit


def test_nested_reference() -> None:
    assert field_names_in(
        {"paint": {"fill-color": ["get", "betreiber"]}}, ["betreiber", "name"]
    ) == {"betreiber"}


def test_key_reference() -> None:
    assert field_names_in(
        {"popup": {"betreiber": {"label": "Operator"}}}, ["betreiber"]
    ) == {"betreiber"}


def test_no_substring_match() -> None:
    assert field_names_in({"label": "betreiber_alt"}, ["betreiber"]) == set()


def test_label_template() -> None:
    """A label's text names its fields in braces (GOAT Style 3.4)."""
    doc = {"symbol": {"label": {"text": "{name}\\n{betreiber} ({flaeche} m²)"}}}
    assert field_names_in(doc, ["betreiber", "name", "art"]) == {"betreiber", "name"}


def test_html_and_feature_placeholders() -> None:
    """Popup HTML, and report templates that prefix the field with ``feature.``."""
    doc = {
        "html": "<b>{{ betreiber }}</b>",
        "page_label": {"template": "Page {page_number}: {feature.name}"},
        "file_name_template": "{{@feature.art}}/{{@page_number}}",
    }
    assert field_names_in(doc, ["betreiber", "name", "art", "page_number"]) == {
        "betreiber",
        "name",
        "art",
        "page_number",
    }


def test_liquid_in_popups() -> None:
    """Liquid tags and outputs name fields, filter arguments included."""
    doc = {
        "html": "{% if flaeche > 100 %}Gross{% endif %} {{ a | default: b }}",
    }
    assert field_names_in(doc, ["flaeche", "a", "b", "Gross"]) == {"flaeche", "a", "b"}


def test_cql_filter() -> None:
    cql = {"op": "=", "args": [{"property": "betreiber"}, "Stadt"]}
    assert field_names_in(cql, ["betreiber", "Stadt_alt"]) == {"betreiber"}


def test_scalars_and_empty() -> None:
    assert field_names_in(None, ["a"]) == set()
    assert field_names_in([1, True, 2.5, None], ["1"]) == set()
    assert field_names_in({"a": "b"}, []) == set()


def test_replaceable() -> None:
    def place(kind: PlaceKind, published: bool = False) -> ColumnPlace:
        return ColumnPlace(
            kind=kind,
            project_id=uuid4(),
            project_name="P",
            workflow_id=None,
            label="x",
            published=published,
        )

    assert not replaceable(place("labels", published=True))

    assert {
        kind
        for kind in (
            "style",
            "labels",
            "filter",
            "popup",
            "table",
            "project_filter",
            "widget",
            "report",
            "workflow",
        )
        if replaceable(place(kind))  # type: ignore[arg-type]
    } == {"style", "labels", "filter", "popup"}


STYLE_FIXTURES = Path(__file__).parents[1] / "style" / "fixtures"


def _fixture_styles() -> list[tuple[str, dict[str, Any]]]:
    styles = [
        (f"spec:{e['line']}", e["doc"])
        for e in json.loads((STYLE_FIXTURES / "spec_examples.json").read_text())
        if isinstance(e["doc"], dict) and e["doc"].get("kind") == "vector"
    ]
    styles += [
        (f"default:{e['geometry']}", e["style"])
        for e in json.loads((STYLE_FIXTURES / "default_styles.json").read_text())
    ]
    styles += [
        (f"legend:{e['id']}", e["style"])
        for e in json.loads((STYLE_FIXTURES / "legend_cases.json").read_text())["cases"]
    ]
    return styles


@pytest.mark.parametrize(
    "doc", [doc for _, doc in _fixture_styles()], ids=[i for i, _ in _fixture_styles()]
)
def test_finds_every_field_a_style_reads(doc: dict[str, Any]) -> None:
    """Cross-check against the style checker's own reading of a document."""
    fields = referenced_fields(doc)
    assert field_names_in(doc, fields) == fields


# Rewriting: the Review dialog's replacements (apply_replacements)


def _errors(doc: Any) -> list[str]:
    return [i.code for i in parse_for_write(doc)[1] if i.level == "error"]


@pytest.mark.parametrize(
    "doc", [doc for _, doc in _fixture_styles()], ids=[i for i, _ in _fixture_styles()]
)
def test_a_rename_reaches_every_field_a_style_reads(doc: dict[str, Any]) -> None:
    """Each field the style checker reads is renamed where it reads it, and
    nothing else changes: renaming it back gives the document again."""
    for field in sorted(referenced_fields(doc)):
        renamed = rewrite_fields(doc, {field: "zz_neu"})
        assert referenced_fields(renamed) == (referenced_fields(doc) - {field}) | {
            "zz_neu"
        }, field
        assert rewrite_fields(renamed, {"zz_neu": field}) == doc, field
        assert _errors(renamed) == _errors(doc), field


@pytest.mark.parametrize(
    "doc", [doc for _, doc in _fixture_styles()], ids=[i for i, _ in _fixture_styles()]
)
def test_turning_a_field_off_leaves_a_valid_style(doc: dict[str, Any]) -> None:
    """None turns each use of the field off: the style no longer reads it and
    breaks no structural rule it kept before."""
    for field in sorted(referenced_fields(doc)):
        off = rewrite_fields(doc, {field: None})
        assert field not in referenced_fields(off), field
        assert set(_errors(off)) <= set(_errors(doc)), (field, _errors(off))


def test_rewrite_leaves_its_input_alone() -> None:
    doc = {"symbol": {"label": {"text": "{betreiber}"}}}
    rewrite_fields(doc, {"betreiber": "traeger"})
    rewrite_fields(doc, {"betreiber": None})
    assert doc == {"symbol": {"label": {"text": "{betreiber}"}}}


def test_rename_in_templates() -> None:
    """Label placeholders, Liquid outputs and tags, filters and feature
    placeholders; a quoted string, a longer name and plain text stay."""
    doc = {
        "symbol": {
            "label": {
                "text": "{betreiber} ({betreiber_alt}) {name | upcase}",
                "priority": {"field": "betreiber"},
            }
        },
        "popup": {
            "html": (
                "<b>{{ betreiber }}</b>{% if betreiber > 1 %}x{% endif %}"
                '{{ "betreiber" }} betreiber {{@feature.betreiber}}'
            ),
        },
    }
    assert rewrite_fields(doc, {"betreiber": "traeger"}) == {
        "symbol": {
            "label": {
                "text": "{traeger} ({betreiber_alt}) {name | upcase}",
                "priority": {"field": "traeger"},
            }
        },
        "popup": {
            "html": (
                "<b>{{ traeger }}</b>{% if traeger > 1 %}x{% endif %}"
                '{{ "betreiber" }} betreiber {{@feature.traeger}}'
            ),
        },
    }


def test_rename_leaves_values_and_names_alone() -> None:
    """Only the places a field is read change: a category value, a class
    name or a style name spelled like the column stay."""
    doc = {
        "name": "betreiber",
        "classify": [
            {
                "field": "betreiber",
                "method": "categories",
                "classes": [{"name": "betreiber", "values": ["betreiber"]}],
            }
        ],
    }
    assert rewrite_fields(doc, {"betreiber": "traeger"}) == {
        "name": "betreiber",
        "classify": [
            {
                "field": "traeger",
                "method": "categories",
                "classes": [{"name": "betreiber", "values": ["betreiber"]}],
            }
        ],
    }


def test_rename_in_cql_and_legacy_properties() -> None:
    query = {
        "op": "and",
        "args": [
            {"op": "=", "args": [{"property": "betreiber"}, "Stadt"]},
            {"op": ">", "args": [{"property": "flaeche"}, 10]},
        ],
    }
    assert rewrite_fields(query, {"betreiber": "traeger"})["args"][0] == {
        "op": "=",
        "args": [{"property": "traeger"}, "Stadt"],
    }
    legacy = {
        "color_field": {"name": "betreiber", "type": "string"},
        "text_label": {"field": "betreiber", "size": 12},
        "interaction": {
            "content": [{"type": "field_list", "attributes": [{"name": "betreiber"}]}]
        },
    }
    assert rewrite_fields(legacy, {"betreiber": "traeger"}) == {
        "color_field": {"name": "traeger", "type": "string"},
        "text_label": {"field": "traeger", "size": 12},
        "interaction": {
            "content": [{"type": "field_list", "attributes": [{"name": "traeger"}]}]
        },
    }


def test_labels_off() -> None:
    """None removes the labels that show the field ("Labels off") and keeps
    the other parts of the record."""
    doc = {
        "version": "1.0.0",
        "kind": "vector",
        "symbol": {
            "fill": {"color": "#00aa00"},
            "label": {"text": "{betreiber}", "size": 12},
        },
        "rules": [
            {
                "id": "r1",
                "when": {"op": "=", "args": [{"property": "art"}, "x"]},
                "label": {"text": "{name}"},
            }
        ],
    }
    assert rewrite_fields(doc, {"betreiber": None}) == {
        "version": "1.0.0",
        "kind": "vector",
        "symbol": {"fill": {"color": "#00aa00"}},
        "rules": doc["rules"],
    }


def test_off_in_filters_and_rules() -> None:
    """A filter condition on the field goes, and a logical operator left with
    one condition becomes it; a filter of only that condition is no filter.
    A style rule whose condition goes, goes with it."""
    one = {"op": "=", "args": [{"property": "betreiber"}, "Stadt"]}
    other = {"op": ">", "args": [{"property": "flaeche"}, 10]}
    assert rewrite_fields({"op": "and", "args": [one, other]}, {"betreiber": None}) == (
        other
    )
    assert rewrite_fields(
        {"op": "or", "args": [one, other, other]}, {"betreiber": None}
    ) == {"op": "or", "args": [other, other]}
    assert rewrite_fields(one, {"betreiber": None}) is None
    assert rewrite_fields({"op": "not", "args": [one]}, {"betreiber": None}) is None
    doc = {"rules": [{"id": "r1", "when": one}, {"id": "r2", "when": other}]}
    assert rewrite_fields(doc, {"betreiber": None}) == {
        "rules": [{"id": "r2", "when": other}]
    }


def test_off_in_popups() -> None:
    """A popup attribute or block on the field goes; a popup whose HTML shows
    it is off."""
    doc = {
        "popup": {
            "blocks": [
                {
                    "type": "fields",
                    "attributes": [{"field": "betreiber"}, {"field": "name"}],
                },
                {"type": "badge", "field": "betreiber"},
            ]
        }
    }
    assert rewrite_fields(doc, {"betreiber": None}) == {
        "popup": {"blocks": [{"type": "fields", "attributes": [{"field": "name"}]}]}
    }
    assert (
        rewrite_fields({"popup": {"html": "{{ betreiber }}"}}, {"betreiber": None})
        == {}
    )


def test_off_then_rename() -> None:
    doc = {
        "symbol": {
            "label": {"text": "{a}"},
            "fill": {"color": {"field": "b", "palette": "x"}},
        }
    }
    assert rewrite_fields(doc, {"a": None, "b": "c"}) == {
        "symbol": {"fill": {"color": {"field": "c", "palette": "x"}}}
    }
