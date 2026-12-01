"""Tests for borrowed-meter routing, range pruning and warning-line deferral."""
import math

import pytest

from src.domain import transfer
from src.domain.transfer import fit_scale  # noqa: F401


def linear_scale(name, a, b, slope=1.0, offset=0.0, lo=0.0, hi=100.0, steps=21, tail_floor=0.005):
    """Build a scale whose ``a`` readings map near-linearly onto ``b``."""
    a_values = [lo + (hi - lo) * i / (steps - 1) for i in range(steps)]
    b_values = [slope * value + offset for value in a_values]
    return fit_scale(name, a, b, a_values, b_values, tail_floor=tail_floor)


def test_fit_and_convert_roundtrip():
    scale = linear_scale("s", "borrow", "house", slope=2.0, offset=5.0)
    assert scale.other("borrow") == "house"
    # The knots clip the extreme tails, so only the middle converts exactly.
    assert scale.convert("borrow", 50.0) == pytest.approx(105.0, abs=1.0)
    assert scale.convert("house", 105.0) == pytest.approx(50.0, abs=1.0)
    assert scale.span("borrow") == (0.0, 100.0)


def test_fit_rejects_self_pairing():
    with pytest.raises(ValueError):
        fit_scale("s", "same", "same", [1, 2], [1, 2], 0.005)


def test_direct_route_is_accepted_with_calibrated_interval():
    borrow = linear_scale("borrow-scale", "borrow", "house", slope=2.0, offset=5.0)
    house = linear_scale("house-scale", "house", "reference")
    decision = transfer.onboard(borrow, [house], warning=40.0)
    assert decision.accepted
    assert decision.status == transfer.ACCEPTED
    assert [route.meters for route in decision.routes] == [("borrow", "house", "reference")]
    # Borrow spans 0-100 and maps onto house 5-205; the house meter only
    # calibrated 0-100, so readings above 47.5 would extrapolate and are cut.
    assert transfer.usable_intervals(decision.routes) == [[0.0, 47.5]]


def test_out_of_range_segment_shrinks_route():
    borrow = linear_scale("borrow-scale", "borrow", "house", slope=1.0)
    # The house meter never saw readings above 50, so the route stops there.
    house = linear_scale("house-scale", "house", "reference", hi=50.0)
    found = transfer.routes("borrow", [borrow, house])
    assert len(found) == 1
    low, high = found[0].interval
    assert math.isclose(low, 0.0, abs_tol=0.5)
    assert high < 100.0
    assert borrow.convert("borrow", high) <= 50.0 + 1e-6


def test_route_that_revisits_a_meter_is_dropped():
    a = linear_scale("s1", "borrow", "house")
    b = linear_scale("s2", "house", "attic")
    c = linear_scale("s3", "attic", "house")
    assert transfer.routes("borrow", [a, b, c]) == []
    decision = transfer.onboard(a, [b, c], warning=50.0)
    assert not decision.accepted
    assert decision.status == transfer.UNREACHABLE


def test_cycle_through_reference_is_not_a_simple_path():
    direct = linear_scale("direct", "borrow", "reference")
    back = linear_scale("back", "reference", "house")
    again = linear_scale("again", "house", "reference")
    found = transfer.routes("borrow", [direct, back, again])
    assert [route.meters for route in found] == [("borrow", "reference")]


def test_two_routes_to_venue_that_agree_are_accepted():
    borrow = linear_scale("borrow", "borrow", "house")
    house_a = linear_scale("house", "house", "reference")
    merged = transfer.onboard(borrow, [house_a], warning=50.0)
    assert merged.accepted


def test_warning_straddle_defers_and_reports_two_routes():
    # The borrowed meter pairs with two different house meters, and the two
    # house scales disagree about where 100 lux sits.
    borrow_a = linear_scale("borrow-a", "borrow", "house-a", slope=1.0)
    house_a = linear_scale("house-a-scale", "house-a", "reference", slope=2.0)
    borrow_b = linear_scale("borrow-b", "borrow", "house-b", slope=1.0)
    house_b = linear_scale("house-b-scale", "house-b", "reference", slope=1.0, offset=150.0)
    # Onboard the two house scales first; then the borrowed meter's second
    # pairing creates a second route that straddles the line.
    graph, decisions = transfer.onboard_batch([house_a, house_b, borrow_a, borrow_b], [], warning=100.0)
    assert [decision.status for _, decision in decisions] == [
        transfer.ACCEPTED, transfer.ACCEPTED, transfer.ACCEPTED, transfer.DEFERRED,
    ]
    deferred = decisions[-1][1]
    assert deferred.blocking is not None
    first, second = deferred.blocking
    assert borrow_b.name in (*first.scale_names, *second.scale_names)
    # A deferred scale is not part of the accepted graph.
    assert borrow_b.name not in {scale.name for scale in graph}


def test_straddle_detection_is_reading_dependent():
    high = linear_scale("high", "borrow", "reference", offset=150.0)
    low = linear_scale("low", "borrow", "reference")
    found = transfer.routes("borrow", [high, low])
    assert len(found) == 2
    assert transfer.find_straddle(found, warning=100.0) is not None
    # With the warning line outside both ranges the routes agree.
    assert transfer.find_straddle(found, warning=500.0) is None


def test_merge_intervals_joins_touching_ranges():
    assert transfer.merge_intervals([(0, 10), (10, 20), (30, 40)]) == [(0.0, 20.0), (30.0, 40.0)]
    assert transfer.merge_intervals([(5, 5)]) == []


def test_chained_scale_through_prior_onboarded_meter():
    # borrow -> house -> transit -> reference, where transit was onboarded earlier.
    borrow = linear_scale("borrow-scale", "borrow", "house")
    house = linear_scale("house-scale", "house", "transit")
    transit = linear_scale("transit-scale", "transit", "reference")
    decision = transfer.onboard(borrow, [house, transit], warning=50.0)
    assert decision.accepted
    assert decision.routes[0].meters == ("borrow", "house", "transit", "reference")
    assert len(decision.routes[0].scales) == 3


def test_sequential_onboarding_counts_earlier_ones():
    # A second borrowed meter reaches the venue only through the first one.
    first = linear_scale("first", "tour-1", "house")
    house = linear_scale("house", "house", "reference")
    second = linear_scale("second", "tour-2", "tour-1")
    # The house scale must be onboarded before anything that leans on it, and
    # the second borrowed meter is only reachable once the first is accepted.
    graph, decisions = transfer.onboard_batch([house, first, second], [], warning=50.0)
    assert [decision.status for _, decision in decisions] == [
        transfer.ACCEPTED, transfer.ACCEPTED, transfer.ACCEPTED,
    ]
    assert [scale.name for scale in graph] == ["house", "first", "second"]
    # Without the first scale the second cannot reach the venue.
    assert transfer.onboard(second, [house], warning=50.0).status == transfer.UNREACHABLE


def test_deferred_scale_keeps_previous_route():
    house = linear_scale("house", "house", "reference")
    base = linear_scale("base", "borrow", "house")
    decision = transfer.onboard(base, [house], warning=50.0)
    assert decision.accepted
    conflicting = linear_scale("conflict", "borrow", "spare", offset=0.0)
    spare = linear_scale("spare-scale", "spare", "reference", offset=500.0)
    deferred = transfer.onboard(conflicting, [house, spare, base], warning=50.0)
    assert deferred.status == transfer.DEFERRED
    # The previous usable interval, not the new one, is what remains in force.
    assert deferred.usable == transfer._intervals(transfer.routes("borrow", [house, base]))


def test_onboard_rejects_duplicate_name():
    house = linear_scale("house", "house", "reference")
    with pytest.raises(ValueError):
        transfer.onboard(house, [house], warning=50.0)


def test_route_view_round_trips_numbers():
    borrow = linear_scale("borrow-scale", "borrow", "house", slope=2.0)
    house = linear_scale("house-scale", "house", "reference")
    decision = transfer.onboard(borrow, [house], warning=40.0)
    view = transfer.route_view(decision.routes[0])
    assert view["meters"] == ["borrow", "house", "reference"]
    assert view["scales"] == ["borrow-scale", "house-scale"]
    assert view["interval"] == [0.0, 50.0]
    assert view["venue_lux"][0] <= view["venue_lux"][1]


def test_payload_round_trip():
    scale = linear_scale("s", "borrow", "house")
    restored = transfer.load(transfer.payload(scale))
    assert restored == scale


def test_plan_orders_and_reports_readback():
    house = linear_scale("house", "house", "reference")
    first = linear_scale("first", "tour-1", "house")
    second = linear_scale("second", "tour-2", "tour-1")
    accepted, views = transfer.plan([house], [first, second], warning=50.0, supersede=False)
    assert [scale.name for scale in accepted] == ["first", "second"]
    assert [view["status"] for view in views] == [transfer.ACCEPTED, transfer.ACCEPTED]
    assert views[0]["usable_intervals"] == [[0.0, 100.0]]
    assert views[0]["blocking"] is None


def test_plan_reports_blocking_routes_on_deferral():
    house = linear_scale("house", "house", "reference")
    low = linear_scale("low", "borrow", "house")
    spare = linear_scale("spare", "spare", "reference", offset=500.0)
    high = linear_scale("high", "borrow", "spare")
    accepted, views = transfer.plan([house, spare, low], [high], warning=50.0)
    assert accepted == []
    view = views[0]
    assert view["status"] == transfer.DEFERRED
    assert view["blocking"] is not None
    assert len(view["blocking"]["routes"]) == 2
    for route in view["blocking"]["routes"]:
        assert route["meters"][0] == "borrow"
        assert route["interval"][0] <= route["interval"][1]


def test_plan_reports_out_of_range_with_empty_blocking():
    # The borrowed meter maps onto house readings 50-150, but the house scale
    # only calibrated 0-40, so no borrowed reading stays in range.
    house = linear_scale("house", "house", "reference", hi=40.0)
    borrow = linear_scale("borrow", "borrow", "house", offset=50.0)
    accepted, views = transfer.plan([house], [borrow], warning=50.0)
    assert accepted == []
    assert views[0]["status"] == transfer.OUT_OF_RANGE
    assert views[0]["blocking"] is None


def test_route_at_exactly_the_warning_line_straddles_below():
    # Route A never dips below 100 (it starts at exactly 100), route B stays
    # below 90. "At or above" includes the line, so this must straddle.
    a = linear_scale("a", "tour", "ra")
    ha = linear_scale("ha", "ra", "reference", offset=100.0)
    b_low = linear_scale("b", "tour", "rb", hi=90.0, steps=91)
    hb = linear_scale("hb", "rb", "reference", hi=90.0)
    found = transfer.routes("tour", [a, ha, b_low, hb])
    assert len(found) == 2
    assert transfer.find_straddle(found, warning=100.0) is not None


def test_two_agreeing_routes_do_not_straddle():
    # Both routes put every reading firmly on the same side of the line.
    a = linear_scale("a", "tour", "ra")
    ha = linear_scale("ha", "ra", "reference", offset=200.0)
    b = linear_scale("b", "tour", "rb")
    hb = linear_scale("hb", "rb", "reference", offset=250.0)
    found = transfer.routes("tour", [a, ha, b, hb])
    assert len(found) == 2
    assert transfer.find_straddle(found, warning=100.0) is None


def test_routes_from_real_algorithm_handoff():
    from src.domain import algorithm
    from src.domain.contract import Parameters
    from src.domain.fixture import sample_rows

    result = algorithm.evaluate(sample_rows(), Parameters())
    galleries = result["diagnostics"]["galleries"]
    approved = [
        transfer.from_handoff(f"run:{gallery}", gallery, fitted)
        for gallery, fitted in galleries.items()
    ]
    assert {scale.name for scale in approved} == {"run:weaving", "run:ceremony", "run:tools"}

    # A borrowed meter paired identity-wise with the weaving meter spans the
    # same reference readings, so it should onboard cleanly.
    references = sorted(row["reference_lux"] for row in sample_rows() if row["gallery"] == "weaving")
    borrow = transfer.fit_scale("tour-1", "tour-1", "weaving", references, references, 0.005)
    accepted, views = transfer.plan(approved, [borrow], warning=100.0)
    assert [scale.name for scale in accepted] == ["tour-1"]
    assert views[0]["status"] == transfer.ACCEPTED
    low, high = views[0]["usable_intervals"][0]
    assert low < high
    assert views[0]["routes"][0]["meters"] == ["tour-1", "weaving", "reference"]


def test_supersede_replaces_prior_scale_on_retry():
    house = linear_scale("house", "house", "reference")
    first = linear_scale("borrow-v1", "borrow", "house")
    refined = linear_scale("borrow-v2", "borrow", "house", offset=0.5)
    graph, decisions = transfer.onboard_batch(
        [refined], [house, first], warning=60.0, supersede=True,
    )
    assert decisions[0][1].accepted
    assert [scale.name for scale in graph] == ["house", "borrow-v2"]


def test_supersede_keeps_prior_scale_when_retry_defers():
    house = linear_scale("house", "house", "reference")
    first = linear_scale("borrow-v1", "borrow", "house")
    # A different pairing of the borrowed meter conflicts with the first.
    spare = linear_scale("spare", "spare", "reference", offset=500.0)
    conflict = linear_scale("borrow-v2", "borrow", "spare")
    graph, decisions = transfer.onboard_batch(
        [conflict], [house, first, spare], warning=50.0, supersede=True,
    )
    # v2 has a different pairing, so it supersedes nothing; it is deferred and
    # the original graph is untouched.
    assert decisions[0][1].status == transfer.DEFERRED
    assert {scale.name for scale in graph} == {"house", "borrow-v1", "spare"}


def test_supersede_same_pairing_that_defers_restores_prior_scale():
    # borrow reaches the venue through house (v1) and, separately, through a
    # spare meter whose scale agrees with v1. A re-measured v2 on the same
    # house pairing shifts the values and would straddle the spare branch.
    house = linear_scale("house", "house", "reference")
    v1 = linear_scale("borrow-v1", "borrow", "house")
    spare = linear_scale("spare", "spare", "reference")
    branch = linear_scale("branch", "borrow", "spare")
    v2 = linear_scale("borrow-v2", "borrow", "house", offset=70.0)
    graph, decisions = transfer.onboard_batch(
        [branch, v2], [house, v1, spare], warning=50.0, supersede=True,
    )
    assert decisions[0][1].accepted
    assert decisions[1][1].status == transfer.DEFERRED
    # v2 deferred, so v1 must remain in force for future retries.
    assert {scale.name for scale in graph} == {"house", "borrow-v1", "spare", "branch"}
