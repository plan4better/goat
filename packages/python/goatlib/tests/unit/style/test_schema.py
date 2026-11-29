import json
from importlib import resources

import pytest
from goatlib.style.schema import SCHEMA_ID, json_schema

from .conftest import load_examples


def checked_in() -> dict:
    return json.loads(
        resources.files("goatlib.style")
        .joinpath("data", "goat-style.schema.json")
        .read_text()
    )


def test_the_checked_in_schema_is_current() -> None:
    assert json_schema() == checked_in()


def test_schema_shape() -> None:
    schema = json_schema()
    assert (
        schema["$id"]
        == SCHEMA_ID
        == "https://goat.plan4better.de/schemas/goat-style-1.json"
    )
    assert {"LayerStyle", "MapDocument", "catalog"} <= set(schema["$defs"])
    assert "goat:green" in schema["$defs"]["catalog"]["properties"]["palettes"]["enum"]


VALID = [e for e in load_examples() if not e["expect"] and e["target"] != "maplibre"]


def test_valid_spec_examples_fit_the_schema() -> None:
    jsonschema = pytest.importorskip("jsonschema")
    schema = json_schema()
    validators = {
        root: jsonschema.Draft202012Validator({**schema, "$ref": f"#/$defs/{root}"})
        for root in ("LayerStyle", "MapDocument")
    }
    failures = []
    for ex in VALID:
        validator = validators["MapDocument" if ex["target"] == "map" else "LayerStyle"]
        failures += [
            (ex["line"], e.message[:120]) for e in validator.iter_errors(ex["doc"])
        ]
    assert failures == []


def test_schema_lists_the_per_layer_keys() -> None:
    from goatlib.style.models.parts import PER_LAYER_KEYS

    assert json_schema()["x-per-layer"] == sorted(PER_LAYER_KEYS)


def test_schema_carries_the_default_ranges() -> None:
    from goatlib.style.colors import DEFAULT_RANGES

    assert json_schema()["x-default-ranges"] == {
        k: list(v) for k, v in DEFAULT_RANGES.items()
    }


def test_schema_carries_the_icon_groups() -> None:
    from goatlib.style.catalog import icon_groups

    assert json_schema()["x-icon-groups"] == icon_groups()


def test_schema_carries_scene_tables() -> None:
    from goatlib.style.schema import json_schema

    schema = json_schema()
    assert schema["x-scene-auto"]["dark"]["sky.color"] == "#1D4877"
    assert "x-scene-night" not in schema
    assert schema["x-scene-defaults"] == {
        "terrain.exaggeration": 1,
        "buildings.opacity": 0.6,
        "storey_height": 3,
    }


def test_schema_carries_the_raster_renders_whose_popup_is_on() -> None:
    """The one list of raster renders that open a popup without a `popup` key
    (spec 9.7); the web reads it from the generated sources."""
    from goatlib.style.defaults import RASTER_POPUP_ON_BY_DEFAULT

    assert json_schema()["x-raster-popup-on"] == list(RASTER_POPUP_ON_BY_DEFAULT)
    assert RASTER_POPUP_ON_BY_DEFAULT == ("continuous", "categorical", "hillshade")


def test_schema_takes_the_seventeen_blends_on_both_layer_kinds() -> None:
    defs = json_schema()["$defs"]
    blends = [
        "normal",
        "darken",
        "multiply",
        "color-burn",
        "lighten",
        "screen",
        "color-dodge",
        "plus-lighter",
        "overlay",
        "soft-light",
        "hard-light",
        "difference",
        "exclusion",
        "hue",
        "saturation",
        "color",
        "luminosity",
    ]
    for model in ("VectorStyle", "RasterStyle"):
        node = defs[model]["properties"]["blend"]
        assert node["anyOf"][0]["enum"] == blends, model
        assert "Zoom" not in json.dumps(node)
