"""Computed class limits rounded to nice numbers (`round: true` on a classification)."""

import copy

import pytest
from goatlib.style.compute import Breaks, apply_computed, is_nice, nice_breaks


def test_unrounded_breaks_become_multiples_of_1_2_or_5_times_a_power_of_ten() -> None:
    raw = [1957.385, 3402.118, 5611.77, 8120.4]
    out = nice_breaks(raw, 120.5, 19000.9)
    assert out == [2000, 3500, 5500, 8000]
    assert all(is_nice(b) for b in out)
    assert out == sorted(set(out)) and len(out) == 4


def test_a_break_moves_by_less_than_a_quarter_of_the_narrowest_class() -> None:
    raw = [12.0, 18.0]
    out = nice_breaks(raw, 0, 30)
    assert out == [12, 18]
    assert nice_breaks([10.4, 19.7], 0, 30) == [10, 20]


def test_small_values_get_decimals() -> None:
    out = nice_breaks([0.0123, 0.0251, 0.0377], 0.001, 0.09)
    assert out == [0.01, 0.025, 0.04]
    assert len(out) == 3 and out == sorted(out)


def test_when_nothing_nice_keeps_the_count_the_raw_breaks_remain() -> None:
    raw = [1.00001, 1.00002]
    assert nice_breaks(raw, 1.0, 1.0001) == raw


def test_negative_breaks_and_zero() -> None:
    assert nice_breaks([-48.2, -9.7, 11.3, 52.9], -120, 130) == [-50, -10, 10, 50]


@pytest.mark.parametrize(
    "value",
    [0, 1, 2, 5, 10, 12, 20, 50, 100, 0.5, 0.25, 2.5, 25, 250, 1000, 3500, 0.02, -50],
)
def test_is_nice_accepts_at_most_two_significant_digits(value: float) -> None:
    assert is_nice(value)


@pytest.mark.parametrize("value", [1957.385, 0.0123, 1234, 1.05, -123])
def test_is_nice_rejects_more_digits(value: float) -> None:
    assert not is_nice(value)


DOC = {
    "version": "1.0.0",
    "kind": "vector",
    "symbol": {"fill": {"color": "#cccccc"}},
    "classify": [
        {
            "id": "d",
            "field": "d",
            "method": "natural_breaks",
            "count": 5,
            "palette": "colorbrewer:OrRd",
        }
    ],
}
KEY = ("breaks", "d", "natural_breaks", "5")
STATS = {KEY: Breaks((1957.385, 3402.118, 5611.77, 8120.4), 120.5, 19000.9, False)}


def _limits(doc: dict) -> list[float]:
    return [k["to"] for k in doc["classify"][0]["classes"] if "to" in k]


def test_round_true_rounds_computed_limits_and_keeps_the_data_domain() -> None:
    doc = copy.deepcopy(DOC)
    doc["classify"][0]["round"] = True
    out, _ = apply_computed(doc, STATS, geometry="polygon", fingerprint="f", at="t")
    assert all(is_nice(b) for b in _limits(out))
    assert out["classify"][0]["computed"]["domain"] == [120.5, 19000.9]


def test_without_round_the_limits_stay_as_computed() -> None:
    out, _ = apply_computed(
        copy.deepcopy(DOC), STATS, geometry="polygon", fingerprint="f", at="t"
    )
    assert _limits(out) == [1957.385, 3402.118, 5611.77, 8120.4]


def test_manual_classes_are_never_rounded_or_recomputed() -> None:
    doc = copy.deepcopy(DOC)
    c = doc["classify"][0]
    c.update(method="manual", round=True)
    c["classes"] = [
        {"to": 1957.385},
        {"from": 1957.385, "to": 3402.118},
        {"from": 3402.118},
    ]
    out, _ = apply_computed(doc, {}, geometry="polygon", fingerprint="f", at="t")
    assert _limits(out) == [1957.385, 3402.118]


def test_one_crowded_limit_does_not_keep_the_others_raw() -> None:
    # 100.4 sits next to the minimum: only a fine level fits it; 200.9 rounds to 200.
    out = nice_breaks([100.4, 200.9], 100, 300)
    assert out == [100.5, 200]


def test_a_limit_gets_a_finer_level_when_the_coarse_ones_do_not_fit_it() -> None:
    out = nice_breaks([10.2, 10.9, 55.3, 80.4], 10, 100)
    assert len(out) == 4 and out == sorted(out) and len(set(out)) == 4
    assert 10 < out[0] and out[-1] < 100
    assert out[2:] == [60, 80]


def test_per_limit_rounding_keeps_count_order_and_bounds() -> None:
    import random

    rng = random.Random(7)
    for _ in range(300):
        low = rng.uniform(-50, 50)
        n = rng.randint(1, 6)
        raw = sorted(low + rng.uniform(0.001, 500) for _ in range(n))
        high = raw[-1] + rng.uniform(0.001, 300)
        out = nice_breaks(raw, low, high)
        assert len(out) == len(raw)
        assert all(a < b for a, b in zip(out, out[1:]))
        assert low < out[0] and out[-1] < high
