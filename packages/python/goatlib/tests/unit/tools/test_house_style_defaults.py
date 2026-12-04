"""Accessibility results take the theme hue with transparency (house style)."""

import pytest
from goatlib.tools import style as tool_style

pytestmark = pytest.mark.unit


def test_catchment_bands_are_one_orange_hue_family_darkest_nearest() -> None:
    assert len(tool_style.CATCHMENT_ORANGE) == 5
    assert tool_style.CATCHMENT_ORANGE[-1] == "#d3a174"
    doc = tool_style.catchment_bands(
        "cost_step", [5, 10, 15, 20, 25], "polygon", "Travel time", "min"
    )
    classes = doc["classify"][0]["classes"]
    colors = [c["fill"]["color"] for c in classes]
    # the smallest step is the nearest and gets the darkest color
    assert colors[0] == "#d3a174"
    assert colors[-1] == "#f6dcc3"
    assert doc["symbol"]["fill"]["opacity"] == 0.7
    assert "outline" not in doc["symbol"] or doc["symbol"]["outline"] is False
    assert doc["order"] == {"by": "classes"}


def test_catchment_lines_and_points_carry_the_same_transparency() -> None:
    line = tool_style.catchment_bands(
        "c", [5, 10], "line", "t", "min", symbol={"line": {"width": 3}}
    )
    assert line["symbol"]["line"]["width"] == 3
    assert line["symbol"]["line"]["opacity"] == 0.7
    point = tool_style.catchment_bands("c", [5, 10], "point", "t", "min")
    assert point["symbol"]["marker"]["opacity"] == 0.7
