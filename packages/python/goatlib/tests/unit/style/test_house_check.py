"""The house style check, decided from stored styles and the map."""

import pytest
from goatlib.style.house_check import HOUSE_CODES, MapLayer, house_issues
from goatlib.style.issues import CODES


def codes(issues: list) -> list[str]:
    return [i.code for i in issues]


def classes(
    colors: list[str],
    *,
    round_: bool | None = None,
    method: str = "quantile",
    limits=None,
) -> list[dict]:
    limits = limits or [10, 20, 30, 40][: len(colors) - 1]
    ks = []
    for i, color in enumerate(colors):
        k: dict = {"id": f"c{i + 1}", "fill": {"color": color}}
        if i > 0:
            k["from"] = limits[i - 1]
        if i < len(limits):
            k["to"] = limits[i]
        ks.append(k)
    c: dict = {
        "id": "d",
        "field": "d",
        "title": "Density (residents per km²)",
        "method": method,
        "count": len(colors),
        "classes": ks,
    }
    if round_ is not None:
        c["round"] = round_
    return [c]


def result(
    colors: list[str], *, opacity: float = 0.8, outline: bool = False, **kw
) -> dict:
    symbol: dict = {"fill": {"color": colors[0], "opacity": opacity}}
    if outline:
        symbol["outline"] = {"color": "auto", "width": 1}
    return {
        "version": "1.0.0",
        "kind": "vector",
        "symbol": symbol,
        "classify": classes(colors, **kw),
    }


BLUES = ["#d4e5f2", "#90bfdb", "#5396c1", "#2f6fa5", "#1f3f66"]


def plain(color: str, *, opacity: float = 1, fill: bool = True) -> dict:
    sym: dict = {"fill": {"color": color, "opacity": opacity} if fill else False}
    if not fill:
        sym = {"fill": False, "outline": {"color": "#4a4a4a", "width": 1.5}}
    return {"version": "1.0.0", "kind": "vector", "symbol": sym}


def layer(
    i: int,
    doc: dict | None,
    geometry: str = "polygon",
    *,
    visible: bool = True,
    name: str | None = None,
    features=None,
) -> MapLayer:
    return MapLayer(
        id=i,
        name=name or f"L{i}",
        geometry=geometry,
        visible=visible,
        document=doc,
        features=features,
    )


def check(i: int, layers: list[MapLayer], **kw) -> list:
    return house_issues(i, layers, basemap_tone=kw.pop("tone", "light"), **kw)


def test_house_codes_are_new_and_info_or_warning() -> None:
    assert not set(HOUSE_CODES) & set(CODES)
    assert set(HOUSE_CODES.values()) <= {"info", "warning"}


def test_a_good_map_has_no_issues() -> None:
    layers = [
        layer(1, result(BLUES, round_=True)),
        layer(2, plain("#9aa0a6", fill=False)),
    ]
    assert check(1, layers) == [] and check(2, layers) == []


def test_a_map_without_a_result_is_never_flagged() -> None:
    layers = [layer(1, plain("#ff0000")), layer(2, plain("#00ff00"))]
    assert check(1, layers) == [] and check(2, layers) == []


def test_hidden_layers_and_rasters_give_nothing() -> None:
    layers = [
        layer(1, result(BLUES, opacity=1.0), visible=False),
        layer(
            2,
            {"version": "1.0.0", "kind": "raster", "render": {"type": "image"}},
            geometry="polygon",
        ),
    ]
    assert check(1, layers) == [] and check(2, layers) == []


@pytest.mark.parametrize("opacity", [0.2, 1.0])
def test_result_opacity_out_of_range(opacity: float) -> None:
    [issue] = [
        i
        for i in check(1, [layer(1, result(BLUES, opacity=opacity))])
        if i.code == "opacity_out_of_range"
    ]
    assert issue.level == "info" and issue.path == "/symbol/fill/opacity"


def test_a_layer_opacity_counts() -> None:
    doc = result(BLUES, opacity=0.8)
    doc["opacity"] = 0.4
    assert "opacity_out_of_range" in codes(check(1, [layer(1, doc)]))


def test_context_fill_above_half_opacity_is_flagged_but_an_outline_is_not() -> None:
    res = layer(1, result(BLUES))
    assert "opacity_out_of_range" in codes(
        check(2, [res, layer(2, plain("#c8c8c8", opacity=0.9))])
    )
    assert check(2, [res, layer(2, plain("#c8c8c8", opacity=0.4))]) == []
    assert check(2, [res, layer(2, plain("#c8c8c8", fill=False))]) == []


def test_a_pale_lowest_class_on_a_light_basemap() -> None:
    pale = ["#f7fbff", "#c6dbef", "#6baed6", "#2171b5", "#08306b"]
    issues = check(1, [layer(1, result(pale, opacity=0.7))])
    assert "pale_lowest_class" in codes(issues)
    # an outline, a darker start, a dark basemap or imagery each answer it
    assert "pale_lowest_class" not in codes(
        check(1, [layer(1, result(pale, opacity=0.7, outline=True))])
    )
    assert "pale_lowest_class" not in codes(
        check(1, [layer(1, result(BLUES, opacity=0.8))])
    )
    assert "pale_lowest_class" not in codes(
        check(1, [layer(1, result(pale, opacity=0.7))], tone="dark")
    )
    assert "pale_lowest_class" not in codes(
        check(1, [layer(1, result(pale, opacity=0.7))], imagery=True)
    )


def test_unrounded_computed_limits() -> None:
    doc = result(BLUES, limits=[1957.385, 3402.118, 5611.77, 8120.4])
    [issue] = [i for i in check(1, [layer(1, doc)]) if i.code == "unrounded_breaks"]
    assert '"round": true' in issue.message
    rounded = result(BLUES, round_=True, limits=[1957.385, 3402.118, 5611.77, 8120.4])
    assert "unrounded_breaks" not in codes(check(1, [layer(1, rounded)]))
    nice = result(BLUES, limits=[2000, 3500, 5500, 8000])
    assert "unrounded_breaks" not in codes(check(1, [layer(1, nice)]))


def test_manual_limits_are_flagged_only_for_more_than_three_decimals() -> None:
    fine = result(BLUES, method="manual", limits=[1250, 2250, 3250, 4250])
    assert "unrounded_breaks" not in codes(check(1, [layer(1, fine)]))
    long = result(BLUES, method="manual", limits=[0.12345, 0.2, 0.3, 0.4])
    assert "unrounded_breaks" in codes(check(1, [layer(1, long)]))


def test_fitted_classes_are_left_alone() -> None:
    doc = result(BLUES, limits=[1957.385, 3402.118, 5611.77, 8120.4])
    doc["classify"][0]["fit"] = True
    assert "unrounded_breaks" not in codes(check(1, [layer(1, doc)]))


def test_a_saturated_context_layer() -> None:
    res = layer(1, result(BLUES))
    issues = check(2, [res, layer(2, plain("#e31a1c", opacity=0.9))])
    assert "saturated_context" in codes(issues)
    assert "saturated_context" not in codes(
        check(2, [res, layer(2, plain("#e31a1c", opacity=0.3))])
    )
    assert check(2, [res, layer(2, plain("#9aa0a6", opacity=0.4))]) == []


def test_many_saturated_icons_need_a_known_count() -> None:
    icons = {
        "version": "1.0.0",
        "kind": "vector",
        "symbol": {"marker": {"color": "#e31a1c", "icon": "goat:shop", "size": 18}},
    }
    res = layer(1, result(BLUES))
    assert "many_saturated_icons" in codes(
        check(2, [res, layer(2, icons, "point", features=900)])
    )
    assert "many_saturated_icons" not in codes(
        check(2, [res, layer(2, icons, "point", features=None)])
    )
    assert "many_saturated_icons" not in codes(
        check(2, [res, layer(2, icons, "point", features=50)])
    )
    zoomed = {
        **icons,
        "symbol": {
            "marker": {
                **icons["symbol"]["marker"],
                "icon": {
                    "zoom": [[14, "goat:circle-solid"], [15, "goat:shop"]],
                    "interpolate": "step",
                },
            }
        },
    }
    assert "many_saturated_icons" not in codes(
        check(2, [res, layer(2, zoomed, "point", features=900)])
    )


@pytest.mark.parametrize(
    ("palette", "expected"),
    [
        ("colorbrewer:RdYlGn", True),
        ("colorbrewer:YlGn", False),
        ("colorbrewer:Blues", False),
        ("colorbrewer:PuOr", False),
    ],
)
def test_red_to_green_is_an_info_for_the_palette(palette: str, expected: bool) -> None:
    doc = {
        "version": "1.0.0",
        "kind": "vector",
        "symbol": {"fill": {"color": "#cccccc", "opacity": 0.8}},
        "classify": [
            {
                "id": "d",
                "field": "d",
                "method": "quantile",
                "count": 5,
                "palette": palette,
                "round": True,
            }
        ],
    }
    issues = [i for i in check(1, [layer(1, doc)]) if i.code == "red_to_green"]
    assert bool(issues) is expected
    if expected:
        assert issues[0].level == "info" and "do not repeat it" in issues[0].message


def test_red_to_green_class_colors_and_muted_oev_colors() -> None:
    loud = result(["#d7191c", "#fdae61", "#ffffbf", "#a6d96a", "#1a9641"], round_=True)
    assert "red_to_green" in codes(check(1, [layer(1, loud)]))
    # the reversed direction counts too
    assert "red_to_green" in codes(
        check(
            1,
            [
                layer(
                    1,
                    result(
                        ["#1a9641", "#a6d96a", "#ffffbf", "#fdae61", "#d7191c"],
                        round_=True,
                    ),
                )
            ],
        )
    )
    oev = result(
        ["#46ab65", "#9ed17c", "#ddeba8", "#efdf9c", "#e7a063", "#d88176"],
        round_=True,
        limits=[10, 20, 30, 40, 50],
    )
    assert "red_to_green" not in codes(check(1, [layer(1, oev)]))


def test_a_result_covered_by_a_layer_of_the_same_geometry_above_it() -> None:
    res = layer(1, result(BLUES), name="Result")
    cover = layer(2, plain("#c8c8c8", opacity=0.9), name="Land use")
    [issue] = [i for i in check(1, [cover, res]) if i.code == "result_covered"]
    assert issue.level == "warning" and "Land use" in issue.message
    # A new layer's default fill, at half opacity, covers it too.
    half = layer(2, plain("#5c846c", opacity=0.5), name="Per district")
    assert "result_covered" in codes(check(1, [half, res]))
    # below the result, an outline, hidden, or another geometry: no cover
    assert "result_covered" not in codes(check(1, [res, cover]))
    assert "result_covered" not in codes(
        check(1, [layer(2, plain("#c8c8c8", fill=False)), res])
    )
    assert "result_covered" not in codes(
        check(1, [layer(2, plain("#c8c8c8", opacity=0.9), visible=False), res])
    )
    line = {
        "version": "1.0.0",
        "kind": "vector",
        "symbol": {"line": {"color": "#000000", "width": 2}},
    }
    assert "result_covered" not in codes(check(1, [layer(2, line, "line"), res]))


def test_a_poi_layer_above_small_result_points_covers_them() -> None:
    pts = {
        "version": "1.0.0",
        "kind": "vector",
        "symbol": {"marker": {"color": "#44546a", "size": 5}},
        "classify": [
            {
                "id": "t",
                "field": "t",
                "method": "quantile",
                "count": 3,
                "palette": "colorbrewer:Blues",
                "round": True,
            }
        ],
    }
    poi = {
        "version": "1.0.0",
        "kind": "vector",
        "symbol": {"marker": {"color": "#e31a1c", "icon": "goat:shop", "size": 18}},
    }
    issues = check(
        1,
        [
            layer(2, poi, "point", features=900, name="Shops"),
            layer(1, pts, "point", name="Sites"),
        ],
    )
    assert "result_covered" in codes(issues)


def test_a_quiet_layer_is_hidden_an_outline_grey_or_thin() -> None:
    from goatlib.style.house_check import is_quiet

    assert is_quiet(layer(1, plain("#e31a1c"), visible=False))
    assert is_quiet(layer(1, plain("#e31a1c", fill=False)))
    assert is_quiet(layer(1, plain("#e31a1c", opacity=0.4)))
    assert is_quiet(layer(1, plain("#9aa0a6", opacity=0.9)))
    assert not is_quiet(layer(1, plain("#e31a1c", opacity=0.9)))
    assert not is_quiet(layer(1, result(BLUES)))
    assert is_quiet(layer(1, None))


def test_a_zoom_or_by_attribute_opacity_is_not_read_as_one() -> None:
    zoom = {"zoom": [[8, 0.2], [14, 0.8]], "interpolate": "linear"}
    by_attribute = {"field": "d", "domain": [0, 10], "range": [0.2, 0.9]}
    for form in (zoom, by_attribute):
        doc = result(BLUES, opacity=0.8)
        doc["symbol"]["fill"]["opacity"] = form
        res = layer(1, doc)
        assert "opacity_out_of_range" not in codes(check(1, [res]))
        assert "pale_lowest_class" not in codes(check(1, [res]))
        covering = plain("#c8c8c8")
        covering["symbol"]["fill"]["opacity"] = form
        above = layer(2, covering)
        assert codes(check(2, [above, res])) == []
        assert "result_covered" not in codes(check(1, [above, res]))
        loud = plain("#ff0000")
        loud["symbol"]["fill"]["opacity"] = form
        assert check(2, [res, layer(2, loud)]) == []
    layer_form = result(BLUES, opacity=0.8)
    layer_form["opacity"] = zoom
    assert "opacity_out_of_range" not in codes(check(1, [layer(1, layer_form)]))


def test_red_to_green_is_for_numeric_scales_not_for_categories() -> None:
    loud = ["#d7191c", "#fdae61", "#ffffbf", "#a6d96a", "#1a9641"]
    categorical = result(loud, method="categories", limits=[])
    for k in categorical["classify"][0]["classes"]:
        k.pop("from", None), k.pop("to", None)
        k["values"] = [k["id"]]
    assert "red_to_green" not in codes(check(1, [layer(1, categorical)]))
    with_palette = {
        "version": "1.0.0",
        "kind": "vector",
        "symbol": {"fill": {"color": "#ccc", "opacity": 0.8}},
        "classify": [
            {
                "id": "d",
                "field": "d",
                "method": "categories",
                "count": 5,
                "palette": "colorbrewer:RdYlGn",
            }
        ],
    }
    assert "red_to_green" not in codes(check(1, [layer(1, with_palette)]))
    ramp = {
        "version": "1.0.0",
        "kind": "vector",
        "symbol": {
            "fill": {
                "color": {"field": "d", "palette": "colorbrewer:RdYlGn"},
                "opacity": 0.8,
            }
        },
    }
    assert "red_to_green" in codes(check(1, [layer(1, ramp)]))


def test_a_choropleth_uses_the_choropleth_opacity_range() -> None:
    # 0.5 suits the "result" range (0.5 to 0.75) but is below the choropleth's (0.6 to 0.8)
    assert "opacity_out_of_range" in codes(
        check(1, [layer(1, result(BLUES, opacity=0.5))])
    )
    for fine in (0.6, 0.7, 0.8):
        assert "opacity_out_of_range" not in codes(
            check(1, [layer(1, result(BLUES, opacity=fine))])
        )
    assert "opacity_out_of_range" in codes(
        check(1, [layer(1, result(BLUES, opacity=0.9))])
    )


# The map around the result, the measure and the legend heading (review of the
# styling test, December 2026).


def test_a_second_result_on_the_map_is_named_once_as_several_results() -> None:
    layers = [
        layer(1, result(BLUES, round_=True), name="Share reached"),
        layer(2, result(BLUES, round_=True), "point", name="Census"),
    ]
    issue = next(i for i in check(1, layers) if i.code == "several_results")
    assert issue.params["others"] == ["Census"]
    hidden = [layers[0], layer(2, result(BLUES), "point", visible=False)]
    assert "several_results" not in codes(check(1, hidden))


def test_hundreds_of_loud_points_beside_the_result_are_busy() -> None:
    loud = {
        "version": "1.0.0",
        "kind": "vector",
        "symbol": {"marker": {"color": "#e8590c", "icon": "goat:shop"}},
    }
    grey = {
        "version": "1.0.0",
        "kind": "vector",
        "symbol": {"marker": {"color": "#4a4a4a"}},
    }
    base = layer(1, result(BLUES, round_=True))
    assert "busy_points" in codes(
        check(1, [base, layer(2, loud, "point", features=600)])
    )
    # Small grey dots, a few points or hidden points are fine.
    assert "busy_points" not in codes(
        check(1, [base, layer(2, grey, "point", features=600)])
    )
    assert "busy_points" not in codes(
        check(1, [base, layer(2, loud, "point", features=50)])
    )
    assert "busy_points" not in codes(
        check(1, [base, layer(2, loud, "point", features=600, visible=False)])
    )


def test_one_class_tells_nothing() -> None:
    assert "single_class" in codes(
        check(1, [layer(1, result(["#5396c1"], round_=True))])
    )
    assert "single_class" not in codes(check(1, [layer(1, result(BLUES, round_=True))]))


@pytest.mark.parametrize(
    ("field", "flagged"),
    [
        ("einwohner", True),
        ("residents_total", True),
        ("anzahl_kitas", True),
        ("stop_count", True),
        ("anteil_erreicht", False),
        ("share_reached_pct", False),
        ("einwohnerdichte", False),
        ("stops_per_10000", False),
        ("minutes", False),
        ("total_accessibility", False),  # 2SFCA: places per person
    ],
)
def test_areas_coloured_by_a_count_are_named(field: str, flagged: bool) -> None:
    doc = result(BLUES, round_=True)
    doc["classify"][0]["field"] = field
    assert ("count_on_areas" in codes(check(1, [layer(1, doc)]))) is flagged
    # Points sized or coloured by a count are fine.
    assert "count_on_areas" not in codes(check(1, [layer(1, doc, "point")]))


def test_the_legend_heading_is_words_said_once() -> None:
    raw = result(BLUES, round_=True)
    del raw["classify"][0]["title"]
    raw["classify"][0]["field"] = "residents_total"
    issue = next(i for i in check(1, [layer(1, raw)]) if i.code == "legend_title")
    assert "'residents_total'" in issue.message
    repeated = result(BLUES, round_=True)
    repeated["classify"][0]["title"] = "Share reached"
    assert "legend_title" in codes(check(1, [layer(1, repeated, name="Share reached")]))
    heading = result(BLUES, round_=True)
    heading["legend"] = {"title": "Share reached"}
    assert "legend_title" in codes(check(1, [layer(1, heading, name="Share reached")]))
    named = result(BLUES, round_=True)
    named["classify"][0]["field"] = "Einwohner"
    del named["classify"][0]["title"]
    assert "legend_title" not in codes(check(1, [layer(1, named)]))


def test_points_under_an_opaque_result_are_named_from_both_sides() -> None:
    """Berlin: the stations were moved below the result (filled at 0.9), so
    they could not be seen."""
    stations = MapLayer(
        2,
        "Stations",
        "point",
        True,
        {
            "version": "1.0.0",
            "kind": "vector",
            "symbol": {"marker": {"color": "#1a1a1a", "size": 6}},
        },
    )
    hexes = MapLayer(1, "Walk time", "polygon", True, result(BLUES, opacity=0.9))
    under = [hexes, stations]
    assert "hidden_under_result" in codes(house_issues(1, under))
    assert "hidden_under_result" in codes(house_issues(2, under))
    on_top = [stations, hexes]
    assert "hidden_under_result" not in codes(house_issues(1, on_top))
    assert "hidden_under_result" not in codes(house_issues(2, on_top))
    faint = [
        MapLayer(1, "Walk time", "polygon", True, result(BLUES, opacity=0.4)),
        stations,
    ]
    assert "hidden_under_result" not in codes(house_issues(2, faint))


def test_a_map_image_under_an_opaque_result_is_named() -> None:
    """Landsberg: the heavy rain hint maps (WMS) lay under the retention and
    settlement areas, filled opaquely, and could not be seen."""
    hint_map = MapLayer(
        2,
        "Potentielle Fließwege",
        None,
        True,
        {"version": "1.0.0", "kind": "raster", "render": {"type": "image"}},
    )
    areas = MapLayer(1, "Siedlungsflächen", "polygon", True, result(BLUES, opacity=0.9))
    [issue] = [
        i for i in house_issues(1, [areas, hint_map]) if i.code == "hidden_under_result"
    ]
    assert "'Potentielle Fließwege' lies under 'Siedlungsflächen'" in issue.message
    # On top it is seen; the image itself gets no house issues either way.
    assert "hidden_under_result" not in codes(house_issues(1, [hint_map, areas]))
    assert house_issues(2, [areas, hint_map]) == []
    # Also on a map without a result: two areas in one plain colour each.
    plain_areas = MapLayer(
        1, "Retention", "polygon", True, plain("#2f7d4f", opacity=0.75)
    )
    assert "hidden_under_result" in codes(house_issues(1, [plain_areas, hint_map]))
    faint = MapLayer(1, "Retention", "polygon", True, plain("#2f7d4f", opacity=0.3))
    assert "hidden_under_result" not in codes(house_issues(1, [faint, hint_map]))


def test_a_filled_area_under_a_result_mixes_its_colours() -> None:
    """Landsberg: a classified hexagon grid at 0.75 over districts in orange at
    0.8, both visible: the colours mixed into brown."""
    grid = layer(1, result(BLUES, opacity=0.75), name="Places per child")
    oranges = ["#feedde", "#fdbe85", "#fd8d3c", "#d94701"]
    districts = layer(2, result(oranges), name="Per district")
    land_use = layer(3, plain("#d95f02", opacity=0.8), name="Land use")
    layers = [grid, districts, land_use]
    mixed = [i for i in check(1, layers) if i.code == "fills_mixed"]
    assert [i.params["layer"] for i in mixed] == ["Per district", "Land use"]
    assert (
        mixed[0].level == "warning" and "as an outline or hide it" in mixed[0].message
    )
    # From below too, the result among them: one pair, one piece of advice,
    # never also result_covered with the opposite one.
    assert "fills_mixed" in codes(check(3, layers))
    below = [i for i in check(2, layers) if i.code == "fills_mixed"]
    assert [(i.params["layer"], i.params["result"]) for i in below] == [
        ("Land use", "Per district"),
        ("Per district", "Places per child"),
    ]
    assert "result_covered" not in codes(check(2, layers))
    # Quiet areas below are context: grey, faint, an outline or hidden.
    for quiet in (
        plain("#c8c8c8", opacity=0.8),
        plain("#d95f02", opacity=0.4),
        plain("#4a4a4a", fill=False),
    ):
        assert "fills_mixed" not in codes(check(1, [grid, layer(2, quiet)]))
    assert "fills_mixed" not in codes(
        check(1, [grid, layer(2, result(oranges), visible=False)])
    )
    # Points and lines below are hidden_under_result, never mixed.
    assert "fills_mixed" not in codes(
        check(1, [grid, layer(2, result(oranges), "point")])
    )
