from dataclasses import replace

import pytest
from goatlib.style.catalog import palette_colors
from goatlib.style.context import DataContext
from goatlib.style.defaults import default_style
from goatlib.style.theme import CALM, FILL_ROLES, active_theme


def test_the_active_theme_is_the_built_in_calm_theme_for_every_project() -> None:
    assert active_theme() is CALM
    assert active_theme("some-project") is CALM


def test_the_calm_theme_follows_the_house_style() -> None:
    assert CALM.no_data_color == "#f2f2f2"
    assert CALM.max_classes == 7 and CALM.cat_max == 5
    assert set(CALM.fill_opacity) == set(FILL_ROLES)
    for lo, hi in CALM.fill_opacity.values():
        assert 0 < lo < hi <= 1


def test_the_theme_takes_only_palettes_goat_has() -> None:
    for palette in (CALM.seq, CALM.div, CALM.cat):
        assert palette_colors(palette), palette


def test_new_layers_take_the_colors_they_took_before_the_theme() -> None:
    ctx = DataContext(kind="vector", geometry="polygon")
    bold = palette_colors("carto:Bold")
    assert default_style(ctx)["symbol"]["fill"]["color"] == bold[0]
    assert default_style(ctx, seed="layer-1")["symbol"]["fill"]["color"] in bold


def test_a_different_theme_changes_the_defaults() -> None:
    theme = replace(
        CALM, cat="colorbrewer:Greys", many_points=10, many_points_color="#000000"
    )
    ctx = DataContext(kind="vector", geometry="point", feature_count=11)
    marker = default_style(ctx, seed="x", theme=theme)["symbol"]["marker"]
    assert marker["color"] == "#000000"
    ctx = DataContext(kind="vector", geometry="polygon")
    assert default_style(ctx, seed="x", theme=theme)["symbol"]["fill"][
        "color"
    ] in palette_colors("colorbrewer:Greys")


def test_the_theme_is_immutable() -> None:
    with pytest.raises(Exception):
        CALM.seq = "x"  # type: ignore[misc]
