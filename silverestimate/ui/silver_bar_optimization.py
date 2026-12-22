"""Choose the fewest, or the most, silver bars whose fine weight fits a range.

Weights are whole numbers of hundredths of a gram, so nothing is lost to
rounding and a combination that exists is found. A set of reachable totals is
one large integer with bit ``t`` set when the total ``t`` can be made; adding a
bar is then a single shift, which keeps a full search of hundreds of bars short.
"""

from __future__ import annotations

import time
from bisect import bisect_left
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from math import gcd
from typing import Any

from silverestimate.domain.numeric_policy import (
    WEIGHT_PLACES,
    decimal_value,
    quantize,
)

# The search runs while the user waits. Ordinary stock takes milliseconds.
TIME_LIMIT_SECONDS = 2.0
# Bars recorded by older versions can carry a third decimal, which many bars
# together would turn into a visible difference if it were rounded away.
MAX_WEIGHT_PLACES = 3
# A search that would need more than this (64 MB) counts as taking too long.
MAX_SEARCH_BITS = 2**29


class _TimeUpError(Exception):
    """The search passed its deadline, or would need too much memory."""


@dataclass(frozen=True)
class BarSelection:
    """The chosen bars, and whether every combination was considered.

    ``complete`` is False when time ran out first: ``bars`` then fits the range
    but may not be the fewest or the most, or is empty without that proving
    that nothing fits.
    """

    bars: list[Any]
    complete: bool = True


def find_optimal_combination(
    available_bars: Iterable[Mapping[str, Any]],
    min_target: float,
    max_target: float,
    optimization_type: str,
    *,
    time_limit: float = TIME_LIMIT_SECONDS,
) -> BarSelection:
    """Return the fewest (``min_bars``) or most bars that fit the range."""
    deadline = time.monotonic() + time_limit
    stock = [(decimal_value(bar["fine_weight"]), bar) for bar in available_bars]
    target = decimal_value(min_target), decimal_value(max_target)
    if all(value == quantize(value, MAX_WEIGHT_PLACES) for value, _bar in stock):
        return _find(stock, target, optimization_type, deadline, 0)
    # Bars recorded finer than the search counts can total a little more or less
    # than it thinks. A range widened by the most they can differ misses nothing,
    # so its answer is the best there can be. Only the recorded weights decide
    # whether bars fit; if those do not, look in the plain and a narrowed range.
    best = _find(stock, target, optimization_type, deadline, 1)
    if not best.bars:
        return best
    for margin in (1, 0, -1):
        found = (
            _find(stock, target, optimization_type, deadline, margin)
            if margin < 1
            else best
        )
        total = sum(
            (decimal_value(bar["fine_weight"]) for bar in found.bars), Decimal()
        )
        if found.bars and target[0] <= total <= target[1]:
            as_good = len(found.bars) == len(best.bars)
            return BarSelection(found.bars, complete=best.complete and as_good)
    return BarSelection([], complete=False)


def _find(
    stock: Sequence[tuple[Decimal, Mapping[str, Any]]],
    target: tuple[Decimal, Decimal],
    optimization_type: str,
    deadline: float,
    margin: int,
) -> BarSelection:
    bars, weights, low, high = _whole_units(stock, target, margin)
    counts = _possible_counts(weights, low, high)
    if optimization_type != "min_bars":
        counts.reverse()
    try:
        if not counts or not _reachable(weights, low, high, deadline):
            return BarSelection([])
        unsettled: list[int] = []
        chosen: list[int] | None = None
        for count in counts:
            _check(deadline)
            chosen = _sweep(weights, count, low, high)
            if chosen is not None:
                break
            unsettled.append(count)
    except _TimeUpError:
        return BarSelection([], complete=False)

    # The quick sweep can miss a combination, so every better count that it
    # did not settle is searched in full.
    complete = True
    try:
        # The first few counts are usually enough and the cheapest to search.
        for batch in (unsettled[:4], unsettled[4:]):
            better = _search(weights, batch, low, high, deadline) if batch else None
            if better is not None:
                chosen = better
                break
    except _TimeUpError:
        complete = False
    return BarSelection([bars[index] for index in sorted(chosen or ())], complete)


def _whole_units(
    recorded: Sequence[tuple[Decimal, Mapping[str, Any]]],
    target: tuple[Decimal, Decimal],
    margin: int,
) -> tuple[list[Mapping[str, Any]], list[int], int, int]:
    """Return usable bars lightest first, with weights and range in whole units.

    ``margin`` widens (1) or narrows (-1) the range by what rounding the bars can
    add or take away in total.
    """
    places = WEIGHT_PLACES
    if any(value != quantize(value, WEIGHT_PLACES) for value, _bar in recorded):
        places = MAX_WEIGHT_PLACES

    def units(value: Decimal) -> int:
        return int(quantize(value, places).scaleb(places))

    low = _round_up(target[0], places)
    high = int(target[1].scaleb(places).to_integral_value(ROUND_FLOOR))
    if margin:
        lost = [value - quantize(value, places) for value, _bar in recorded]
        more = _round_up(sum(max(part, Decimal()) for part in lost), places)
        less = _round_up(sum(max(-part, Decimal()) for part in lost), places)
        low, high = (
            (low - more, high + less) if margin > 0 else (low + less, high - more)
        )
        low = max(low, 0)
    usable = sorted(
        ((units(value), bar) for value, bar in recorded if 0 <= units(value) <= high),
        key=lambda pair: pair[0],
    )
    weights = [weight for weight, _bar in usable]
    # No total is above all the bars together, however high the range goes.
    high = min(high, sum(weights))
    # Bars that share a step (all in whole grams, say) need a shorter search.
    step = gcd(*weights) or 1
    return (
        [bar for _weight, bar in usable],
        [weight // step for weight in weights],
        -(-low // step),
        high // step,
    )


def _round_up(value: Decimal | int, places: int) -> int:
    return int(Decimal(value).scaleb(places).to_integral_value(ROUND_CEILING))


def _possible_counts(weights: Sequence[int], low: int, high: int) -> list[int]:
    """Numbers of bars whose lightest and heaviest choices straddle the range."""
    counts = []
    lightest = heaviest = 0
    for count in range(1, len(weights) + 1):
        lightest += weights[count - 1]
        heaviest += weights[-count]
        if lightest <= high and heaviest >= low and low <= high:
            counts.append(count)
    return counts


def _check(deadline: float) -> None:
    if time.monotonic() > deadline:
        raise _TimeUpError


def _window(low: int, high: int) -> int:
    """Bits ``low`` to ``high``, both included."""
    return ((1 << (high - low + 1)) - 1) << low


def _reachable(weights: Sequence[int], low: int, high: int, deadline: float) -> bool:
    """Whether any number of bars at all can make a total in the range."""
    if high > MAX_SEARCH_BITS:
        raise _TimeUpError
    mask = _window(0, high)
    totals = 1
    for weight in weights:
        _check(deadline)
        totals |= (totals << weight) & mask
    return bool(totals & _window(low, high))


def _sweep(weights: Sequence[int], count: int, low: int, high: int) -> list[int] | None:
    """Look for ``count`` bars between the lightest choice and the heaviest.

    One bar at a time moves from its place among the lightest up to its place
    among the heaviest, passing every bar in between.
    """
    size = len(weights)
    others = sum(weights[:count])
    for moving in range(count - 1, -1, -1):
        others -= weights[moving]
        last = size - count + moving
        place = bisect_left(weights, low - others, moving, last + 1)
        if place <= last and weights[place] <= high - others:
            return [*range(moving), place, *range(last + 1, size)]
        others += weights[last]
    return None


def _search(
    weights: Sequence[int], counts: Sequence[int], low: int, high: int, deadline: float
) -> list[int] | None:
    """Return bars for the first of ``counts`` that can be made, or None."""
    size, total = len(weights), sum(weights)
    # Choosing the bars to leave out is the same question, and often smaller.
    if (size - min(counts)) * (total - low) < max(counts) * high:
        left_out = _search_directly(
            weights,
            [size - count for count in counts],
            max(0, total - high),
            total - low,
            deadline,
        )
        if left_out is None:
            return None
        return sorted(set(range(size)).difference(left_out))
    return _search_directly(weights, counts, low, high, deadline)


def _search_directly(
    weights: Sequence[int], counts: Sequence[int], low: int, high: int, deadline: float
) -> list[int] | None:
    totals = _totals_by_count(weights, max(counts), high, deadline)
    window = _window(low, high)
    for count in counts:
        fitting = totals[count] & window
        if fitting:
            return _bars_making(weights, count, _lowest_bit(fitting), deadline)
    return None


def _totals_by_count(
    weights: Sequence[int], most: int, high: int, deadline: float
) -> list[int]:
    """Return, for 0 to ``most`` bars, the totals up to ``high`` they can make."""
    if most * high > MAX_SEARCH_BITS:
        raise _TimeUpError
    mask = _window(0, high)
    totals = [1] + [0] * most
    for used, weight in enumerate(weights, start=1):
        _check(deadline)
        for count in range(min(used, most), 0, -1):
            totals[count] |= (totals[count - 1] << weight) & mask
    return totals


def _bars_making(
    weights: Sequence[int], count: int, total: int, deadline: float
) -> list[int]:
    """Return ``count`` bars that make ``total``, which is known to be possible."""
    if count == 0:
        return []
    if count == len(weights):
        return list(range(count))
    middle = len(weights) // 2
    first, second = weights[:middle], weights[middle:]
    first_totals = _totals_by_count(first, min(count, len(first)), total, deadline)
    second_totals = _totals_by_count(second, min(count, len(second)), total, deadline)
    for taken, totals in enumerate(first_totals):
        rest = count - taken
        if rest >= len(second_totals):
            continue
        shared = totals & _mirrored(second_totals[rest], total)
        if shared:
            part = _lowest_bit(shared)
            return _bars_making(first, taken, part, deadline) + [
                middle + index
                for index in _bars_making(second, rest, total - part, deadline)
            ]
    raise AssertionError("The total cannot be made from these bars.")


def _mirrored(totals: int, total: int) -> int:
    """Turn each total ``t`` into what is missing from it to ``total``."""
    return int(format(totals, f"0{total + 1}b")[::-1], 2)


def _lowest_bit(value: int) -> int:
    return (value & -value).bit_length() - 1


__all__ = ["TIME_LIMIT_SECONDS", "BarSelection", "find_optimal_combination"]
