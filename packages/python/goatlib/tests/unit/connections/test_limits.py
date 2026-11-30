"""The bounds every adapter applies while it builds a description, and the
one size check on the finished description."""

import pytest
from goatlib.connections import limits
from goatlib.connections.documents import DocumentRefused
from goatlib.connections.limits import DescriptionBudget, check_description_size
from goatlib.connections.model import (
    LayerStyle,
    ServiceDescription,
    ServiceLayer,
    TileGrid,
)
from goatlib.connections.resources import (
    OFFERED_STYLES_MAX,
    STYLE_LEGEND_URL_MAX,
    STYLE_TEXT_MAX,
)

pytestmark = pytest.mark.unit


def _description(layers: list[ServiceLayer]) -> ServiceDescription:
    return ServiceDescription(
        kind="wmts",
        address="https://geo.example.org/wmts",
        title="Karten für Köln",
        multiple=False,
        mode="live",
        direct=False,
        layers=layers,
    )


def _layers() -> list[ServiceLayer]:
    # Non-ASCII text, so characters and UTF-8 bytes differ.
    return [
        ServiceLayer(name="a", title="Grünflächen", crs=["EPSG:3857"]),
        ServiceLayer(
            name="b",
            title="東京",
            styles=[LayerStyle(name="s", title="Straßen", is_default=True)],
            grid=TileGrid(tile_matrix_set="q"),
            grids=[TileGrid(tile_matrix_set="q")],
        ),
        ServiceLayer(name="c", title="c", abstract="Ölförderung"),
    ]


def _size(description: ServiceDescription) -> int:
    return len(description.model_dump_json().encode())


def test_constants() -> None:
    assert limits.MAX_LAYERS == 10_000
    assert limits.CRS_LIST_MAX == 32
    assert limits.CRS_CODE_MAX_CHARS == 128
    assert limits.NAME_MAX_CHARS == 255
    assert limits.URL_MAX_CHARS == 4096
    assert limits.PLACEHOLDERS_MAX == 16
    assert limits.STYLES_MAX == 32
    assert limits.ENTRY_COST == 64
    assert limits.DESCRIPTION_MAX_BYTES == 10 * 1024 * 1024


def test_names_fit_what_a_layer_keeps() -> None:
    # A style name or title an adapter keeps must fit the bounds core checks
    # an offered style against, or adding that layer is refused.
    assert limits.NAME_MAX_CHARS == STYLE_TEXT_MAX
    assert limits.URL_MAX_CHARS <= STYLE_LEGEND_URL_MAX
    assert limits.STYLES_MAX <= OFFERED_STYLES_MAX


def test_description_at_the_limit_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    description = _description(_layers())
    size = _size(description)
    assert size > len(description.model_dump_json())  # bytes, not characters
    monkeypatch.setattr(limits, "DESCRIPTION_MAX_BYTES", size)
    check_description_size(description)


def test_description_one_byte_over_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    description = _description(_layers())
    monkeypatch.setattr(limits, "DESCRIPTION_MAX_BYTES", _size(description) - 1)
    with pytest.raises(DocumentRefused) as refused:
        check_description_size(description)
    assert refused.value.reason == "too_large"


@pytest.mark.parametrize("count", [0, 1])
def test_few_layers_counted_exactly(
    monkeypatch: pytest.MonkeyPatch, count: int
) -> None:
    # No layer and a single layer: no comma between layers.
    description = _description(_layers()[:count])
    size = _size(description)
    monkeypatch.setattr(limits, "DESCRIPTION_MAX_BYTES", size)
    check_description_size(description)
    monkeypatch.setattr(limits, "DESCRIPTION_MAX_BYTES", size - 1)
    with pytest.raises(DocumentRefused):
        check_description_size(description)


def test_real_limit_lets_an_ordinary_description_pass() -> None:
    check_description_size(_description(_layers()))


def test_budget_charges_add_up() -> None:
    budget = DescriptionBudget()
    budget.charge("abc", None, "de")
    assert budget.used == 5 + limits.ENTRY_COST
    budget.charge("x", entries=3)
    assert budget.used == 6 + 4 * limits.ENTRY_COST
    # Strings alone, as a list of codes a layer keeps.
    budget.charge("EPSG:3857", entries=0)
    assert budget.used == 15 + 4 * limits.ENTRY_COST


def test_budget_charges_a_size(monkeypatch: pytest.MonkeyPatch) -> None:
    # Text not built yet is charged at its length, worked out first.
    budget = DescriptionBudget()
    budget.charge_size(10)
    assert budget.used == 10
    budget.charge_size(5, entries=2)
    assert budget.used == 15 + 2 * limits.ENTRY_COST
    monkeypatch.setattr(limits, "DESCRIPTION_MAX_BYTES", budget.used + 1)
    budget.charge_size(1)  # exactly at the limit
    with pytest.raises(DocumentRefused) as refused:
        budget.charge_size(1)
    assert refused.value.reason == "too_large"


def test_budget_refuses_past_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(limits, "DESCRIPTION_MAX_BYTES", 2 * limits.ENTRY_COST + 10)
    budget = DescriptionBudget()
    budget.charge("a" * 10, entries=2)  # exactly at the limit
    with pytest.raises(DocumentRefused) as refused:
        budget.charge("b", entries=0)
    assert refused.value.reason == "too_large"
