"""Convert a borrowed touring meter onto the venue reference scale.

A handed-off scale pairs two meters on the same readings and converts a value
seen by one into the value the other would show. Rank-gaussian knots keep the
conversion monotone in both directions, so approved scales form a graph of
meters: a borrowed reading is converted by walking approved scales from the
borrowed meter one segment at a time until the venue reference meter is reached.

Rules enforced here:

* A route never passes the same physical meter twice. A path that would revisit
  a meter is abandoned instead of looped.
* A route is usable only for readings that stay inside every segment's
  calibration range. If any segment leaves its range the whole route is
  discarded for that reading; a route with no usable reading is dropped.
* One borrowed reading may reach the venue over several routes. If one route
  puts it strictly below the warning line while another puts it on or above the
  line, the evidence is ambiguous: onboarding is deferred and the borrowed
  meter keeps its previous route.
* Several scales may be onboarded together. They are processed in order, and
  each later scale is checked against the scales accepted before it.

The module is pure: it works on ``Scale`` values with no storage or HTTP
dependency, so the routing rules are testable on their own.
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass

import numpy as np

from src.domain.algorithm import normal_grid
from src.domain.numeric import number

VENUE_METER = "reference"
MAX_ROUTES = 64
BISECTION_STEPS = 80
EPS = 1e-9

ACCEPTED = "accepted"
DEFERRED = "deferred"
OUT_OF_RANGE = "out_of_range"
UNREACHABLE = "unreachable"


@dataclass(frozen=True)
class Scale:
    """One handed-off scale between two meters, convertible in both directions."""

    name: str
    a: str
    b: str
    a_lux: tuple[float, ...]
    a_gauss: tuple[float, ...]
    b_lux: tuple[float, ...]
    b_gauss: tuple[float, ...]

    def other(self, meter: str) -> str:
        if meter == self.a:
            return self.b
        if meter == self.b:
            return self.a
        raise KeyError(meter)

    def span(self, meter: str) -> tuple[float, float]:
        if meter == self.a:
            xs = self.a_lux
        elif meter == self.b:
            xs = self.b_lux
        else:
            raise KeyError(meter)
        return float(xs[0]), float(xs[-1])

    def convert(self, meter: str, value: float) -> float:
        """Read ``value`` on ``meter`` and return the other meter's reading."""
        if meter == self.a:
            source_x, source_z = self.a_lux, self.a_gauss
            target_z, target_x = self.b_gauss, self.b_lux
        elif meter == self.b:
            source_x, source_z = self.b_lux, self.b_gauss
            target_z, target_x = self.a_gauss, self.a_lux
        else:
            raise KeyError(meter)
        score = float(np.interp(value, source_x, source_z))
        return float(np.interp(score, target_z, target_x))


def fit_scale(name: str, meter: str, anchor: str, meter_values, anchor_values, tail_floor: float) -> Scale:
    """Fit a paired reading set into a handed-off scale in both directions."""
    if meter == anchor:
        raise ValueError("A borrowed meter cannot be paired with itself.")
    if len(meter_values) != len(anchor_values):
        raise ValueError("Paired readings must have the same length.")
    meter_x, meter_z = normal_grid(list(meter_values), tail_floor)
    anchor_x, anchor_z = normal_grid(list(anchor_values), tail_floor)
    return Scale(
        name=name,
        a=meter,
        b=anchor,
        a_lux=tuple(map(float, meter_x)),
        a_gauss=tuple(map(float, meter_z)),
        b_lux=tuple(map(float, anchor_x)),
        b_gauss=tuple(map(float, anchor_z)),
    )


def from_handoff(name: str, gallery: str, transfer: dict) -> Scale:
    """Rebuild a scale from an approved run's handed-off per-gallery knots."""
    return Scale(
        name=name,
        a=gallery,
        b=VENUE_METER,
        a_lux=tuple(float(value) for value in transfer["local_lux_knots"]),
        a_gauss=tuple(float(value) for value in transfer["local_gaussian_knots"]),
        b_lux=tuple(float(value) for value in transfer["reference_lux_knots"]),
        b_gauss=tuple(float(value) for value in transfer["reference_gaussian_knots"]),
    )


def payload(scale: Scale) -> dict:
    """Serialise a scale for storage and read-back."""
    return {
        "name": scale.name, "a": scale.a, "b": scale.b,
        "a_lux": [float(value) for value in scale.a_lux],
        "a_gauss": [float(value) for value in scale.a_gauss],
        "b_lux": [float(value) for value in scale.b_lux],
        "b_gauss": [float(value) for value in scale.b_gauss],
    }


def load(data: dict) -> Scale:
    return Scale(
        name=data["name"], a=data["a"], b=data["b"],
        a_lux=tuple(float(value) for value in data["a_lux"]),
        a_gauss=tuple(float(value) for value in data["a_gauss"]),
        b_lux=tuple(float(value) for value in data["b_lux"]),
        b_gauss=tuple(float(value) for value in data["b_gauss"]),
    )


@dataclass(frozen=True)
class Route:
    """A meter-simple route from the borrowed meter to the venue meter."""

    meters: tuple[str, ...]
    scales: tuple[Scale, ...]
    interval: tuple[float, float]

    @property
    def scale_names(self) -> tuple[str, ...]:
        return tuple(scale.name for scale in self.scales)

    @property
    def target(self) -> str:
        return self.meters[-1]

    def value(self, reading: float) -> float:
        meter = self.meters[0]
        value = float(reading)
        for scale in self.scales:
            value = scale.convert(meter, value)
            meter = scale.other(meter)
        return value


def merge_intervals(intervals) -> list[tuple[float, float]]:
    """Merge overlapping or touching reading intervals, sorted by lower bound."""
    ordered = sorted((float(lo), float(hi)) for lo, hi in intervals if hi > lo)
    merged: list[list[float]] = []
    for lo, hi in ordered:
        if merged and lo <= merged[-1][1] + EPS:
            merged[-1][1] = max(merged[-1][1], hi)
        else:
            merged.append([lo, hi])
    return [(lo, hi) for lo, hi in merged]


def usable_intervals(routes) -> list[list[float]]:
    """Usable borrowed-reading intervals across routes, rounded for handoff."""
    return [[number(lo), number(hi)] for lo, hi in merge_intervals(route.interval for route in routes)]


def _hop(scale: Scale, meter: str, value: float) -> float:
    """One monotone hop that treats out-of-range input as unbounded.

    ``np.interp`` clamps outside the source range, which would let an
    extrapolated reading masquerade as an in-range boundary value. Returning
    -inf/+inf keeps the composition monotone without ever inventing a value
    inside another segment's calibrated range.
    """
    if meter == scale.a:
        source_x = scale.a_lux
    elif meter == scale.b:
        source_x = scale.b_lux
    else:
        raise KeyError(meter)
    if value < source_x[0]:
        return -math.inf
    if value > source_x[-1]:
        return math.inf
    return scale.convert(meter, value)


def _value_after(meters, scales, hops: int, reading: float) -> float:
    meter = meters[0]
    value = float(reading)
    for scale in scales[:hops]:
        value = _hop(scale, meter, value)
        meter = scale.other(meter)
        if math.isinf(value):
            return value
    return value


def _preimage_lower(meters, scales, hops, target, domain):
    """Smallest reading whose value after ``hops`` reaches ``target``."""
    low, high = domain
    if _value_after(meters, scales, hops, low) >= target:
        return low
    if _value_after(meters, scales, hops, high) < target:
        return None
    for _ in range(BISECTION_STEPS):
        middle = (low + high) / 2
        if _value_after(meters, scales, hops, middle) < target:
            low = middle
        else:
            high = middle
    return (low + high) / 2


def _preimage_upper(meters, scales, hops, target, domain):
    """Largest reading whose value after ``hops`` stays at or below ``target``."""
    low, high = domain
    if _value_after(meters, scales, hops, high) <= target:
        return high
    if _value_after(meters, scales, hops, low) > target:
        return None
    for _ in range(BISECTION_STEPS):
        middle = (low + high) / 2
        if _value_after(meters, scales, hops, middle) <= target:
            low = middle
        else:
            high = middle
    return (low + high) / 2


def _make_route(meters, scales) -> Route | None:
    """Build a route, keeping only readings that stay inside every segment."""
    low, high = scales[0].span(meters[0])
    domain = (low, high)
    for hops in range(1, len(scales)):
        segment_low, segment_high = scales[hops].span(meters[hops])
        lower = _preimage_lower(meters, scales, hops, segment_low, domain)
        upper = _preimage_upper(meters, scales, hops, segment_high, domain)
        if lower is None or upper is None:
            return None
        low = max(low, lower)
        high = min(high, upper)
        if high <= low:
            return None
    if not high > low:
        return None
    return Route(meters=tuple(meters), scales=tuple(scales), interval=(low, high))


def _paths(scales, start: str):
    """Meter-simple paths from ``start`` to the venue meter."""
    adjacency = defaultdict(list)
    for scale in scales:
        adjacency[scale.a].append(scale)
        adjacency[scale.b].append(scale)
    found: list[tuple[tuple[str, ...], tuple[Scale, ...]]] = []

    def walk(meter, meters, chosen):
        if len(found) >= MAX_ROUTES:
            return
        if meter == VENUE_METER:
            found.append((tuple(meters), tuple(chosen)))
            return
        for scale in sorted(adjacency.get(meter, ()), key=lambda item: item.name):
            nxt = scale.other(meter)
            if nxt in meters:
                continue
            walk(nxt, meters + [nxt], chosen + [scale])

    if start == VENUE_METER:
        found.append(((start,), ()))
    else:
        walk(start, [start], [])
    return found


def routes(meter: str, scales) -> list[Route]:
    """Every in-range, meter-simple route from ``meter`` to the venue meter."""
    found = []
    for meters, chosen in _paths(scales, meter):
        if not chosen:
            continue
        route = _make_route(list(meters), list(chosen))
        if route is not None:
            found.append(route)
    found.sort(key=lambda route: (len(route.meters), route.scale_names))
    return found


def _crossing(route: Route, warning: float, domain) -> float:
    """Where a route first reaches the warning line over ``domain``.

    ``-inf`` means the route is never below the line there; ``+inf`` means it
    is always below.
    """
    low, high = domain
    if route.value(low) >= warning:
        return -math.inf
    if route.value(high) < warning:
        return math.inf
    for _ in range(BISECTION_STEPS):
        middle = (low + high) / 2
        if route.value(middle) < warning:
            low = middle
        else:
            high = middle
    return (low + high) / 2


def straddles(first: Route, second: Route, warning: float) -> bool:
    """True when one route is below the warning line and the other is not."""
    low = max(first.interval[0], second.interval[0])
    high = min(first.interval[1], second.interval[1])
    if high <= low:
        return False
    domain = (low, high)
    left = _crossing(first, warning, domain)
    right = _crossing(second, warning, domain)
    if left == right:
        return False
    inner_low, inner_high = min(left, right), max(left, right)
    return low < inner_high and high > inner_low


def find_straddle(routes, warning: float, focus: str | None = None):
    """First pair of routes that disagree across the warning line.

    When ``focus`` names a scale, a pair containing that scale is returned in
    preference, so the reported pair is usually the conflict the candidate
    introduced. A straddle between other routes still counts, because after
    onboarding the reading is reachable over both sides regardless of cause.
    """
    fallback = None
    for index, first in enumerate(routes):
        for second in routes[index + 1:]:
            if not straddles(first, second, warning):
                continue
            if focus is None or focus in (*first.scale_names, *second.scale_names):
                return first, second
            if fallback is None:
                fallback = (first, second)
    return fallback


@dataclass(frozen=True)
class Decision:
    status: str
    routes: tuple[Route, ...]
    usable: tuple[tuple[float, float], ...]
    blocking: tuple[Route, Route] | None

    @property
    def accepted(self) -> bool:
        return self.status == ACCEPTED


def _candidate_routes(candidate: Scale, approved) -> list[Route]:
    """Routes that begin with the candidate itself."""
    found = []
    for meters, chosen in _paths([*approved, candidate], candidate.a):
        if not chosen or chosen[0] is not candidate:
            continue
        route = _make_route(list(meters), list(chosen))
        if route is not None:
            found.append(route)
    found.sort(key=lambda route: (len(route.meters), route.scale_names))
    return found


def _candidate_has_path(candidate: Scale, approved) -> bool:
    return any(
        chosen and chosen[0] is candidate
        for _, chosen in _paths([*approved, candidate], candidate.a)
    )


def onboard(candidate: Scale, approved, warning: float, exclude=()):
    """Decide whether one candidate scale may be adopted.

    ``approved`` is the full graph currently in force and may include a prior
    scale for the same meter pairing. ``exclude`` names the scales that the
    candidate would supersede; they are dropped from the acceptance trial but
    stay in force if the candidate is deferred or unusable.

    A candidate is usable only if it opens a new in-range route for its ``a``
    meter. If that new route and some other route disagree across the warning
    line for a shared reading, onboarding is deferred.
    """
    excluded = list(exclude)
    trial = [scale for scale in approved if scale not in excluded]
    if any(scale.name == candidate.name for scale in trial):
        raise ValueError(f"Scale {candidate.name!r} is already onboarded.")
    before = tuple(routes(candidate.a, approved))
    new_routes = _candidate_routes(candidate, trial)
    if not new_routes:
        status = OUT_OF_RANGE if _candidate_has_path(candidate, trial) else UNREACHABLE
        return Decision(status, before, _intervals(before), None)
    after = tuple(routes(candidate.a, [*trial, candidate]))
    pair = find_straddle(after, warning, focus=candidate.name)
    if pair is not None:
        return Decision(DEFERRED, after, _intervals(before), pair)
    return Decision(ACCEPTED, after, _intervals(after), None)


def _intervals(routes) -> tuple[tuple[float, float], ...]:
    return tuple(merge_intervals(route.interval for route in routes))


def route_view(route: Route) -> dict:
    """Serialise one route for handoff and read-back."""
    low, high = route.interval
    return {
        "meters": list(route.meters),
        "scales": list(route.scale_names),
        "interval": [number(low), number(high)],
        "venue_lux": [number(route.value(low)), number(route.value(high))],
    }


def onboard_batch(candidates, approved, warning: float, supersede: bool = False):
    """Onboard scales in order; each later one sees the scales accepted earlier.

    With ``supersede`` a candidate replaces any already-approved scale for the
    same meter pairing, so a re-measurement can be retried without stacking two
    scales on one pair. A candidate that is not accepted leaves the replaced
    scale in force, so a failed retry never drops coverage it already had.

    Returns ``(accepted_scales, decisions)`` where ``decisions`` pairs each
    candidate with its :class:`Decision`. Deferred and unusable candidates are
    not added, so they do not influence later candidates.
    """
    graph = list(approved)
    decisions = []
    for candidate in candidates:
        pair = frozenset((candidate.a, candidate.b))
        prior = [scale for scale in graph if frozenset((scale.a, scale.b)) == pair]
        exclude = prior if supersede else []
        decision = onboard(candidate, graph, warning, exclude=exclude)
        if decision.accepted:
            graph = [scale for scale in graph if scale not in exclude] + [candidate]
        decisions.append((candidate, decision))
    return graph, decisions


def blocking_view(pair) -> dict | None:
    """The two routes that blocked onboarding, for handoff read-back."""
    if pair is None:
        return None
    first, second = pair
    return {"routes": [route_view(first), route_view(second)]}


def decision_view(candidate: Scale, decision: Decision) -> dict:
    """Serialise one candidate's decision with its fit, usable intervals and blockers."""
    return {
        "name": candidate.name,
        "meter": candidate.a,
        "anchor": candidate.b,
        "status": decision.status,
        "accepted": decision.accepted,
        "usable_intervals": [[number(lo), number(hi)] for lo, hi in decision.usable],
        "blocking": blocking_view(decision.blocking),
        "routes": [route_view(route) for route in decision.routes],
        "scale": payload(candidate),
    }


def scale_from_points(name: str, meter: str, anchor: str, points, tail_floor: float) -> Scale:
    """Fit a candidate scale from point-for-point paired readings."""
    if len(points) < 8:
        raise ValueError("A pairing needs at least eight paired readings.")
    meter_values = [point["meter_lux"] for point in points]
    anchor_values = [point["anchor_lux"] for point in points]
    return fit_scale(name, meter, anchor, meter_values, anchor_values, tail_floor)


def base_graph(handoff_scales, onboarded_scales) -> list[Scale]:
    """Merge run-derived approved scales with already-onboarded borrowed scales.

    One scale per meter pairing is kept. An explicitly onboarded scale wins over
    a run-derived scale for the same pairing, because onboarding is the later,
    deliberate decision. Scale names must stay unique across the merged graph.
    """
    by_pair: dict[frozenset, Scale] = {}
    order: list[frozenset] = []
    for scale in handoff_scales:
        key = frozenset((scale.a, scale.b))
        if key not in by_pair:
            order.append(key)
        by_pair[key] = scale
    for scale in onboarded_scales:
        key = frozenset((scale.a, scale.b))
        if key not in by_pair:
            order.append(key)
        by_pair[key] = scale
    graph = [by_pair[key] for key in order]
    names = [scale.name for scale in graph]
    if len(set(names)) != len(names):
        raise ValueError("Approved scales must have unique names.")
    return graph


def plan(existing, candidates, warning: float, supersede: bool = False):
    """Onboard ``candidates`` on top of the scales already in force.

    ``existing`` is everything already onboarded (earlier batches plus this
    request's approved scales). The return is ``(accepted_scales, views)``
    where ``accepted_scales`` are the candidates that were adopted and ``views``
    are the per-candidate decisions ready for handoff.
    """
    graph, decisions = onboard_batch(candidates, existing, warning, supersede=supersede)
    accepted = []
    views = []
    for candidate, decision in decisions:
        views.append(decision_view(candidate, decision))
        if decision.accepted:
            accepted.append(candidate)
    return accepted, views
