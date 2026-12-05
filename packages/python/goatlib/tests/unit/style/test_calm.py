import pytest
from goatlib.style.calm import DOT_ICON, calm_point_icons
from goatlib.style.context import DataContext
from goatlib.style.validate import validate

CTX = DataContext(kind="vector", geometry="point")


def doc(marker: dict, **extra: object) -> dict:
    return {"version": "1.0.0", "kind": "vector", "symbol": {"marker": marker}, **extra}


def test_an_icon_at_every_zoom_becomes_a_dot_far_out_and_the_icon_close() -> None:
    out = calm_point_icons(
        doc({"shape": "circle", "color": "#d3a174", "size": 18, "icon": "goat:shop"})
    )
    m = out["symbol"]["marker"]
    assert m["icon"] == {
        "zoom": [[14, DOT_ICON], [15, "goat:shop"]],
        "interpolate": "step",
    }
    assert m["size"] == {"zoom": [[14, 5], [15, 18]]}
    assert [i for i in validate(out, CTX) if i.level == "error"] == []


def test_the_input_is_not_changed() -> None:
    d = doc({"icon": "goat:shop", "size": 18})
    calm_point_icons(d)
    assert d["symbol"]["marker"]["icon"] == "goat:shop"


@pytest.mark.parametrize(
    "d",
    [
        doc({"shape": "circle", "size": 6}),
        doc(
            {
                "icon": {
                    "zoom": [[11, "goat:circle-solid"], [15, "goat:shop"]],
                    "interpolate": "step",
                }
            }
        ),
        doc({"icon": "goat:shop"}, render={"type": "heatmap"}),
        doc(
            {"icon": "goat:shop"},
            classify=[
                {
                    "field": "t",
                    "method": "categories",
                    "classes": [{"values": ["a"], "marker": {"icon": "goat:school"}}],
                }
            ],
        ),
        doc({"icon": "goat:shop", "size": {"zoom": [[10, 8], [15, 18]]}}),
    ],
)
def test_other_styles_are_left_alone(d: dict) -> None:
    assert calm_point_icons(d) is d
