"""The map theme: the default look of maps in one data structure.

A theme holds the colours and numbers new layers, tool results, the assistant's
styling guidance and the style check start from. The built-in theme is the house
style ("calm", from Plan4Better's map house style). The fields use the same
meaning as a design kit (`seq`, `div`, `cat`), so an organisation's kit can
override a theme later: `active_theme` is the one place that decides which theme
applies to a project, and today it always returns the built-in one. Nothing here
stores or edits kits.
"""

from dataclasses import dataclass, field
from typing import Mapping

#: Which kind of layer a fill opacity range is for.
FILL_ROLES = ("result", "catchment", "choropleth", "grid", "quality", "context")


@dataclass(frozen=True)
class MapTheme:
    id: str
    name: str
    #: Palette ids, as in a design kit: sequential, diverging; and the categorical colours,
    #: which new layers take their color from (the first is the focus color).
    seq: str = "colorbrewer:Blues"
    div: str = "colorbrewer:PuOr"
    cat: tuple[str, ...] = ("#d3a174", "#4a79a8", "#5c846c", "#a278a6", "#9aa0a6")
    #: The most categories a map keeps in colour before it highlights a few and greys the rest.
    cat_max: int = 5
    #: The most numeric legend entries (classes).
    max_classes: int = 7
    #: Layers that are not the result: grey, or an outline only.
    context_color: str = "#9aa0a6"
    context_fill_opacity_max: float = 0.5
    #: Boundaries: outline only, in this colour and width range (px).
    outline_color: str = "#4a4a4a"
    outline_width: float = 1.5
    outline_width_range: tuple[float, float] = (1.0, 2.5)
    #: Default fill opacity (min, max) per layer role: low enough that streets
    #: and place names show through a result (Landsberg, December 2026).
    fill_opacity: Mapping[str, tuple[float, float]] = field(
        default_factory=lambda: {
            "result": (0.5, 0.75),
            "catchment": (0.5, 0.75),
            "choropleth": (0.6, 0.8),
            "grid": (0.6, 0.75),
            "quality": (0.6, 0.75),
            "context": (0.35, 0.5),
        }
    )
    #: The opacity a new polygon layer, and an accessibility result, start with.
    new_fill_opacity: float = 0.5
    #: The fill opacity of a tool's result areas (inside the "result" range).
    result_fill_opacity: float = 0.7
    catchment_opacity: float = 0.7
    #: A point layer with more points than `many_points` starts small and muted.
    many_points: int = 1000
    many_points_color: str = "#44546a"
    many_points_size: float = 4
    many_points_opacity: float = 0.6
    point_size: float = 6
    #: Icons on points show from this zoom; further out a point is a small dot.
    icons_from_zoom: int = 15
    #: A dot far out, an icon close: sizes of the two.
    far_icon_size: float = 5
    icon_size: float = 18
    line_width: float = 1.5
    no_data_color: str = "#f2f2f2"
    #: Hue per accessibility topic, light to dark (nearest is darkest).
    topic_hues: Mapping[str, tuple[str, ...]] = field(
        default_factory=lambda: {
            "daily_needs": ("#f6dcc3", "#f1d3ba", "#e9c29f", "#e8b587", "#d3a174"),
            "children_education": (
                "#d6c6e0",
                "#bda4cb",
                "#b795c1",
                "#a278a6",
                "#705678",
            ),
            "leisure_nature": ("#d6ecd6", "#afd9b1", "#9bc9a3", "#88ba96", "#5c846c"),
            "mobility_sharing": ("#cfe2ee", "#b3d1e3", "#92c0db", "#679dc6", "#4a79a8"),
        }
    )
    default_topic: str = "daily_needs"

    @property
    def focus_color(self) -> str:
        return self.cat[0]

    @property
    def catchment_hue(self) -> list[str]:
        return list(self.topic_hues[self.default_topic])


CALM = MapTheme(id="calm", name="Calm (house style)")


def active_theme(project_id: str | None = None) -> MapTheme:
    """The theme that applies to a project. Today always the built-in one; an
    organisation's design kit will be looked up here."""
    return CALM
