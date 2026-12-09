from dataclasses import replace

import pytest
from goatlib.style.colors import hex_to_rgb
from goatlib.style.context import DataContext
from goatlib.style.defaults import default_style
from goatlib.style.theme import CALM, FILL_ROLES, active_theme


def test_the_active_theme_is_the_built_in_calm_theme_for_every_project() -> None:
    assert active_theme() is CALM
    assert active_theme("some-project") is CALM


def test_the_calm_theme_follows_the_house_style() -> None:
    assert CALM.focus_color == "#d3a174"
    assert CALM.no_data_color == "#f2f2f2"
    assert CALM.max_classes == 7 and CALM.cat_max == 5
    assert set(CALM.fill_opacity) == set(FILL_ROLES)
    assert CALM.topic_hues[CALM.default_topic][-1] == "#d3a174"
    for lo, hi in CALM.fill_opacity.values():
        assert 0 < lo < hi <= 1


def test_no_calm_color_is_saturated() -> None:
    colors = [*CALM.cat, *(c for hue in CALM.topic_hues.values() for c in hue)]
    for c in colors:
        r, g, b = (v / 255 for v in hex_to_rgb(c)[:3])
        assert max(r, g, b) - min(r, g, b) < 0.45, c


def test_a_different_theme_changes_the_defaults() -> None:
    theme = replace(CALM, cat=("#112233",), many_points=10, many_points_color="#000000")
    ctx = DataContext(kind="vector", geometry="point", feature_count=11)
    marker = default_style(ctx, seed="x", theme=theme)["symbol"]["marker"]
    assert marker["color"] == "#000000"
    ctx = DataContext(kind="vector", geometry="polygon")
    assert (
        default_style(ctx, seed="x", theme=theme)["symbol"]["fill"]["color"]
        == "#112233"
    )


def test_the_theme_is_immutable() -> None:
    with pytest.raises(Exception):
        CALM.seq = "x"  # type: ignore[misc]
