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
)
from goatlib.style.data_check import referenced_fields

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
