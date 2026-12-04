"""Calming a style: points that carry icons at every zoom become a small dot far
out and the icon from the theme's zoom, so a dense layer (a POI catalog layer)
does not cover the map with hundreds of icons."""

import copy
from typing import Any

from goatlib.style.theme import MapTheme, active_theme

#: The library icon of the dot a point is far out.
DOT_ICON = "goat:circle-solid"


def _is_fixed(value: Any) -> bool:
    return not isinstance(value, (dict, list)) or value == {}


def _has_class_icons(doc: dict[str, Any]) -> bool:
    for c in doc.get("classify") or []:
        for k in c.get("classes") or []:
            if isinstance(k.get("marker"), dict) and "icon" in k["marker"]:
                return True
    return False


def calm_point_icons(
    doc: dict[str, Any], theme: MapTheme | None = None
) -> dict[str, Any]:
    """`doc` with a marker icon drawn at every zoom turned into a dot far out
    and the icon from `theme.icons_from_zoom` (the size grows with it).

    Left as it is: a style without a marker icon, an icon that already varies by
    zoom, one with a render type (heatmap, clusters), and classes that set their
    own icons (only the classes know which icon each draws)."""
    theme = theme or active_theme()
    marker = (doc.get("symbol") or {}).get("marker")
    if (
        not isinstance(marker, dict)
        or doc.get("render")
        or not isinstance(marker.get("icon"), str)
        or not _is_fixed(marker.get("size", theme.icon_size))
        or _has_class_icons(doc)
    ):
        return doc
    out = copy.deepcopy(doc)
    m = out["symbol"]["marker"]
    near = theme.icons_from_zoom
    size = m.get("size")
    size = size if isinstance(size, (int, float)) else theme.icon_size
    m["icon"] = {
        "zoom": [[near - 1, DOT_ICON], [near, marker["icon"]]],
        "interpolate": "step",
    }
    m["size"] = {"zoom": [[near - 1, theme.far_icon_size], [near, size]]}
    return out
