"""The optimal list: a combination that exists is found, and it is the best one."""

import random
import time
import tracemalloc
from itertools import combinations

import pytest

from silverestimate.ui.silver_bar_optimization import find_optimal_combination


def _bars(*weights):
    return [{"bar_id": i, "fine_weight": w} for i, w in enumerate(weights, start=1)]


def _best_count(weights, low, high, mode):
    """The answer by trying every combination, in whole hundredths of a gram."""
    units = [round(weight * 100) for weight in weights]
    counts = [
        size
        for size in range(1, len(units) + 1)
        if any(
            round(low * 100) <= sum(chosen) <= round(high * 100)
            for chosen in combinations(units, size)
        )
    ]
    if not counts:
        return 0
    return min(counts) if mode == "min_bars" else max(counts)


def test_fewest_bars_when_the_heaviest_ones_do_not_fit_together():
    found = find_optimal_combination(_bars(60.0, 40.0, 35.0), 70.0, 80.0, "min_bars")

    assert [bar["bar_id"] for bar in found.bars] == [3, 2]
    assert found.complete


def test_most_bars_within_the_range():
    found = find_optimal_combination(
        _bars(50.0, 25.0, 25.0, 25.0), 70.0, 80.0, "max_bars"
    )

    assert sorted(bar["bar_id"] for bar in found.bars) == [2, 3, 4]


def test_most_bars_is_found_when_filling_up_from_the_lightest_overshoots():
    # 10 + 10 is too little and 10 + 10 + 100 too much; only 10 + 100 fits.
    found = find_optimal_combination(_bars(10.0, 10.0, 100.0), 105, 115, "max_bars")

    assert sorted(bar["fine_weight"] for bar in found.bars) == [10.0, 100.0]


def test_most_bars_is_not_settled_by_the_first_combination_that_fits():
    # Two bars of 50 fit, but so do five lighter ones.
    found = find_optimal_combination(
        _bars(50, 50, 19, 20, 20.5, 20.25, 20.25), 99.9, 100.1, "max_bars"
    )

    assert len(found.bars) == 5


@pytest.mark.parametrize("mode", ["min_bars", "max_bars"])
def test_totals_are_exact_to_a_hundredth_of_a_gram(mode):
    # Three times 10.09 g is 30.27 g, over the maximum, however it is rounded.
    assert not find_optimal_combination(_bars(*[10.09] * 3), 29, 30, mode).bars
    assert len(find_optimal_combination(_bars(*[10.09] * 3), 29, 30.27, mode).bars) == 3
    assert not find_optimal_combination(_bars(*[10.09] * 3), 30.28, 31, mode).bars
    # 0.1 + 0.2 is 0.3 here, unlike in binary fractions.
    assert len(find_optimal_combination(_bars(0.1, 0.2), 0.29, 0.3, mode).bars) == 2


@pytest.mark.parametrize("mode", ["min_bars", "max_bars"])
def test_older_weights_with_three_decimals_are_not_rounded_away(mode):
    # Rounded one by one these make 100.00 g; they really weigh 100.40 g.
    bars = _bars(*[1.004] * 100)

    assert len(find_optimal_combination(bars, 100.39, 100.41, mode).bars) == 100
    assert not find_optimal_combination(bars, 99.995, 100.005, mode).bars


@pytest.mark.parametrize("mode", ["min_bars", "max_bars"])
def test_the_recorded_weights_decide_whether_a_list_fits(mode):
    # Each bar rounds up to 9.366 g, so 100 of them seem to make 936.60 g.
    bars = _bars(*[9.365625] * 100)

    assert not find_optimal_combination(bars, 936.59, 936.61, mode).bars
    assert len(find_optimal_combination(bars, 936.55, 936.57, mode).bars) == 100
    nothing = find_optimal_combination(bars, 940, 950, mode)
    assert not nothing.bars and nothing.complete


def test_only_the_best_possible_list_is_called_complete():
    stock = _bars(9.9996, 10, 5.002, 5.002)
    found = find_optimal_combination(stock, 10, 10.01, "min_bars")
    assert len(found.bars) == 1 or not found.complete
    assert 10 <= sum(bar["fine_weight"] for bar in found.bars) <= 10.01

    assert not find_optimal_combination(_bars(1.01), 1, 1.005, "min_bars").bars


@pytest.mark.parametrize("mode", ["min_bars", "max_bars"])
def test_a_range_far_above_the_stock_costs_nothing(mode):
    tracemalloc.start()
    try:
        found = find_optimal_combination(_bars(1.001, 1.002), 2, 999999.99, mode)
        _now, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert len(found.bars) == 2 and found.complete
    assert peak < 1_000_000


@pytest.mark.parametrize("mode", ["min_bars", "max_bars"])
@pytest.mark.parametrize("width", [0.01, 0.5, 10])
def test_matches_trying_every_combination(mode, width):
    rng = random.Random(f"{mode}-{width}")
    solvable = 0
    for _ in range(60):
        weights = [
            rng.choice((10, 25, 50, 100, round(rng.uniform(5, 120), 2)))
            for _ in range(rng.randint(1, 10))
        ]
        # Half the ranges start at a total that some of the bars do make.
        low = (
            round(sum(rng.sample(weights, rng.randint(1, len(weights)))), 2)
            if rng.random() < 0.5
            else round(rng.uniform(5, sum(weights) * 1.1), 2)
        )
        high = round(low + width, 2)

        found = find_optimal_combination(_bars(*weights), low, high, mode)

        assert found.complete
        assert len(found.bars) == _best_count(weights, low, high, mode), (
            weights,
            low,
            high,
        )
        if found.bars:
            solvable += 1
            total = round(sum(bar["fine_weight"] for bar in found.bars), 6)
            assert low <= total <= high
            assert len({bar["bar_id"] for bar in found.bars}) == len(found.bars)
    assert solvable


@pytest.mark.parametrize("mode", ["min_bars", "max_bars"])
def test_a_large_stock_with_a_narrow_range_is_searched_quickly(mode):
    rng = random.Random(7)
    bars = _bars(*[round(rng.uniform(20, 400), 2) for _ in range(200)])

    started = time.perf_counter()
    found = find_optimal_combination(bars, 5000, 5000.01, mode, time_limit=20)
    elapsed = time.perf_counter() - started

    assert found.complete
    assert 5000 <= round(sum(b["fine_weight"] for b in found.bars), 6) <= 5000.01
    assert elapsed < 10


@pytest.mark.parametrize("mode", ["min_bars", "max_bars"])
def test_running_out_of_time_is_not_reported_as_nothing_fits(mode):
    found = find_optimal_combination(_bars(60, 40), 99, 101, mode, time_limit=-1)

    assert not found.bars
    assert not found.complete


@pytest.mark.parametrize("mode", ["min_bars", "max_bars"])
def test_no_bars_and_too_little_stock_fit_nothing(mode):
    for bars in ([], _bars(0), _bars(5, 5)):
        found = find_optimal_combination(bars, 20, 30, mode)
        assert found.bars == [] and found.complete
