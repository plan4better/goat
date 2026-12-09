"""Default documents for new layers (imports, tools, catalog promotion)."""

import hashlib
from typing import Any

from goatlib.style.catalog import palette_colors
from goatlib.style.context import DataContext
from goatlib.style.theme import MapTheme, active_theme

#: The reference defaults (spec section 18): what an absent key means. Documents
#: stay as their author wrote them, so only renderers apply these; they are
#: published in the JSON Schema as `x-defaults`. Defaults that depend on the
#: document (the pattern color is the fill color, arrows take the line color, the
#: icon on a hollow marker takes the marker color, the label placement follows the
#: geometry, a raster color scale draws crisp cells while `raster.resampling` holds
#: for images and hillshade alone) are the compiler's.
REFERENCE_DEFAULTS: dict[str, Any] = {
    "opacity": 1,
    "blend": "normal",
    "min_zoom": 0,
    "max_zoom": 24,
    "fill.color": "#2bb381",
    "fill.opacity": 1,
    "fill.pattern": "none",
    "fill.pattern_spacing": 10,
    "fill.pattern_width": 2,
    "outline.color": "#ffffff",
    "outline.width": 1,
    "outline.opacity": 1,
    "outline.dash": "solid",
    "outline.position": "center",
    "line.color": "#2166ac",
    "line.width": 2,
    "line.opacity": 1,
    "line.dash": "solid",
    "line.cap": "butt",
    "line.join": "round",
    "line.offset": 0,
    "line.blur": 0,
    "casing.color": "#ffffff",
    "casing.width": 1,
    "casing.opacity": 1,
    "arrows.placement": "repeat",
    "arrows.direction": "forward",
    "arrows.spacing": 100,
    "arrows.size": 10,
    "arrows.icon": "goat:arrow",
    "arrows.turn_with_line": True,
    "marker.shape": "circle",
    "marker.color": "#2bb381",
    "marker.fill": True,
    "marker.size": 8,
    "marker.opacity": 1,
    "marker.icon_color": "#ffffff",
    "marker.rotation": 0,
    "marker.anchor": "center",
    "marker.offset": [0, 0],
    "marker.allow_overlap": False,
    "label.size": 12,
    "label.color": "#3a3541",
    "label.halo.color": "#ffffff",
    "label.halo.width": 1.5,
    "label.font.weight": "regular",
    "label.font.style": "normal",
    "label.offset": [0, 0],
    "label.max_width": 120,
    "label.transform": "none",
    "label.letter_spacing": 0,
    "label.line_height": 1.2,
    "label.spacing": 250,
    "label.padding": 2,
    "label.allow_overlap": False,
    "extrude.height": 10,
    "extrude.base": 0,
    "extrude.unit": "m",
    "format.decimals": "auto",
    "format.thousands_separator": True,
    "format.abbreviate": False,
    "format.always_show_sign": False,
    "format.percent": False,
    "zoom.interpolate": "linear",
    "zoom.base": 1.6,
    "heatmap.radius": 26,
    "heatmap.intensity": 1,
    "heatmap.opacity": 1,
    "heatmap.weight": 1,
    "heatmap.palette": "d3:magma",
    "cluster.look": "circle",
    "cluster.count": "center",
    "cluster.value": {"op": "count"},
    "cluster.radius": 50,
    "cluster.cluster_until_zoom": 14,
    "cluster.min_points": 2,
    "h3.resolution": "auto",
    "h3.value": {"op": "count"},
    "h3.palette": "colorbrewer:OrRd",
    "h3.opacity": 0.85,
    "h3.outline.color": "#ffffff",
    "h3.outline.width": 1,
    "h3.extrude.tallest": 1000,
    "h3.extrude.base": 0,
    "h3.extrude.scale": "sqrt",
    "raster.opacity": 1,
    "raster.blend": "normal",
    "raster.resampling": "linear",
    "raster.brightness": 0,
    "raster.contrast": 0,
    "raster.saturation": 0,
    "raster.hue": 0,
    "continuous.palette": "goat:elevation",
    "continuous.interpolate": "linear",
    "continuous.outside": "clamp",
    "hillshade.method": "standard",
    "hillshade.direction": 315,
    "hillshade.altitude": 45,
    "hillshade.exaggeration": 0.5,
    "hillshade.shadow_color": "#000000",
    "hillshade.highlight_color": "#ffffff",
    "hillshade.accent_color": "#000000",
    "popup.enabled": True,
    "popup.trigger": "click",
    "popup.mode": "simple",
    "popup.layout": "popup",
    "popup.anchor": "top_right",
    "popup.header": "standard",
    "popup.highlight_active_feature": True,
    "legend.classes": "filter",
    "legend.display": "standard",
}

#: The raster renders whose popup is on without a `popup` key, on click (spec
#: 9.7): the colour scales, whose cell values the map's tiles hold. Images, and
#: so map services, have none. The web reads this list from the schema
#: (`x-raster-popup-on`).
RASTER_POPUP_ON_BY_DEFAULT = ("continuous", "categorical", "hillshade")


def _color(seed: str | None, theme: MapTheme) -> str:
    colors = palette_colors(theme.cat) or ["#2bb381"]
    if seed is None:
        return colors[0]
    return colors[hashlib.sha256(seed.encode()).digest()[0] % len(colors)]


def default_style(
    ctx: DataContext, *, seed: str | None = None, theme: MapTheme | None = None
) -> dict[str, Any]:
    """A minimal valid document for a dataset; `seed` (the layer id) picks the
    color from the theme's categorical palette, so the same layer always gets
    the same color. A point layer with many points starts as small muted
    circles."""
    theme = theme or active_theme()
    if ctx.kind == "raster":
        # Files and map services draw at full opacity, so the colors on the map match the legend.
        return {"version": "1.0.0", "kind": "raster", "render": {"type": "image"}}
    color = _color(seed, theme)
    if ctx.geometry == "point":
        if ctx.feature_count is not None and ctx.feature_count > theme.many_points:
            marker: dict[str, Any] = {
                "shape": "circle",
                "color": theme.many_points_color,
                "size": theme.many_points_size,
                "opacity": theme.many_points_opacity,
            }
        else:
            marker = {"shape": "circle", "color": color, "size": theme.point_size}
        symbol: dict[str, Any] = {"marker": marker}
    elif ctx.geometry == "line":
        symbol = {"line": {"color": color, "width": theme.line_width}}
    else:
        # A light fill, so the basemap shows through, with a thin outline in a
        # darker shade of the fill, which follows the fill's color.
        symbol = {
            "fill": {"color": color, "opacity": theme.new_fill_opacity},
            "outline": {"color": "auto", "width": 1},
        }
    return {"version": "1.0.0", "kind": "vector", "symbol": symbol}
