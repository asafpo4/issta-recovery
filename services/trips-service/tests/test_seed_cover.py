"""Task 3b-1: the verified email covers every future flight (D or A) that has a booking.

pick_cover is pure; plan_bookings uses it. The repair of old rows is a later step."""

import dataclasses
import random
from datetime import timedelta

import pytest

from app.seed import SeedParams, flight_key, pick_cover, plan_bookings
from tests.test_seed import NOW, make_table, weekly_rows

MINE = "verified@example.org"


def f(name, hour=10):
    """A flight key: number, direction, time. Time makes the order of the flights."""
    return (name, "D", NOW + timedelta(hours=hour))


# ---- pick_cover (pure) ----


def test_a_booking_that_shares_two_flights_covers_both_with_one_pick():
    a, b = f("A", 10), f("B", 20)
    edges = [(1, a, b), (2, a, None), (3, None, b)]
    assert pick_cover(edges, set()) == {1}


def test_bookings_that_cover_one_flight_each_are_both_needed():
    a, b = f("A", 10), f("B", 20)
    assert pick_cover([(1, a, None), (2, b, None)], set()) == {1, 2}


def test_a_covered_flight_needs_no_pick():
    a, b = f("A", 10), f("B", 20)
    assert pick_cover([(1, a, b)], {a, b}) == set()
    assert pick_cover([(1, a, b)], {a}) == {1}  # b is still open


def test_a_flight_with_none_needs_no_cover():
    a = f("A", 10)
    assert pick_cover([(1, a, None)], set()) == {1}
    assert pick_cover([(1, None, None)], set()) == set()


def test_a_flight_with_no_booking_changes_nothing():
    assert pick_cover([], set()) == set()


def test_fewer_extra_emails_wins_when_the_gain_is_equal():
    a, b = f("A", 10), f("B", 20)
    # b is covered already. Booking 1 would add a second email on b; booking 2 does not.
    assert pick_cover([(1, a, b), (2, a, None)], {b}) == {2}


def test_the_lowest_booking_key_wins_a_full_tie():
    a = f("A", 10)
    assert pick_cover([(7, a, None), (3, a, None), (5, a, None)], set()) == {3}


def test_more_gain_beats_a_lower_booking_key():
    a, b = f("A", 10), f("B", 20)
    assert pick_cover([(1, a, None), (9, a, b)], set()) == {9}


def test_the_covered_set_is_not_changed():
    a, b = f("A", 10), f("B", 20)
    covered = {b}
    pick_cover([(1, a, b)], covered)
    assert covered == {b}


def test_the_answer_does_not_depend_on_the_order_of_the_edges():
    flights = [f(f"F{i}", 10 + i) for i in range(8)]
    rng = random.Random(1)
    edges = [(i, rng.choice(flights), rng.choice(flights)) for i in range(1, 30)]
    edges = [e for e in edges if e[1] != e[2]]
    answers = {frozenset(pick_cover(edges, set()))}
    for seed in range(20):
        shuffled = edges[:]
        random.Random(seed).shuffle(shuffled)
        answers.add(frozenset(pick_cover(shuffled, set())))
    assert len(answers) == 1


def test_every_flight_with_a_booking_ends_covered():
    flights = [f(f"F{i}", 10 + i) for i in range(10)]
    rng = random.Random(2)
    edges = [(i, rng.choice(flights), rng.choice(flights)) for i in range(1, 40)]
    edges = [e for e in edges if e[1] != e[2]]
    picked = pick_cover(edges, set())
    got = {x for e in edges if e[0] in picked for x in e[1:]}
    assert got == {x for e in edges for x in e[1:]}


# ---- plan_bookings ----


def verified_plan(table, **changes):
    params = SeedParams(verified_email=MINE, **changes)
    return plan_bookings(table, NOW, params, set(), params.cap, {})


def future(plan_):
    """The flights of a plan that still need cover: the ones after NOW."""
    return {flight_key(x) for b in plan_ for x in (b.outbound, b.return_flight) if x.scheduled_time > NOW}


def test_every_future_flight_of_the_plan_has_a_verified_booking(table_fixture):
    plan_ = verified_plan(table_fixture)
    covered = {flight_key(x) for b in plan_ if b.traveler_email == MINE for x in (b.outbound, b.return_flight)}
    assert future(plan_) <= covered
    assert any(b.outbound.scheduled_time > NOW for b in plan_)


def test_return_flights_are_covered_too(table_fixture):
    plan_ = verified_plan(table_fixture)
    returns = {flight_key(b.return_flight) for b in plan_}
    covered = {flight_key(x) for b in plan_ if b.traveler_email == MINE for x in (b.outbound, b.return_flight)}
    assert returns and returns <= covered


def test_the_plan_has_a_small_number_of_verified_bookings(table_fixture):
    plan_ = verified_plan(table_fixture)
    flights = {flight_key(x) for b in plan_ for x in (b.outbound, b.return_flight) if x.scheduled_time > NOW}
    verified = sum(b.traveler_email == MINE for b in plan_)
    assert (len(flights) + 1) // 2 <= verified <= len(flights)
    assert verified < len(plan_)


def test_a_past_outbound_alone_does_not_get_the_verified_email(table_fixture):
    plan_ = verified_plan(table_fixture)
    for b in plan_:
        if b.outbound.scheduled_time <= NOW and b.traveler_email == MINE:
            # the booking is there only for its return flight
            assert b.return_flight.scheduled_time > NOW
    abroad = [b for b in plan_ if b.outbound.scheduled_time <= NOW]
    assert abroad  # the test table has travelers already abroad


def test_no_verified_email_means_only_fake_addresses(table_fixture):
    plan_ = plan_bookings(table_fixture, NOW, SeedParams(), set(), 1000, {})
    assert plan_ and all(b.traveler_email.endswith("@example.com") for b in plan_)


def test_the_plan_is_the_same_except_for_the_email(table_fixture):
    # the random sequence is unchanged: same seed gives the same bookings with and without the verified address
    with_mine = verified_plan(table_fixture)
    without = plan_bookings(table_fixture, NOW, SeedParams(), set(), 1000, {})
    assert [dataclasses.replace(b, traveler_email="") for b in with_mine] == [
        dataclasses.replace(b, traveler_email="") for b in without
    ]


def test_the_same_inputs_give_the_same_plan(table_fixture):
    assert verified_plan(table_fixture) == verified_plan(table_fixture)


def test_a_flight_already_covered_before_gets_no_new_pick(table_fixture):
    first = verified_plan(table_fixture)
    covered = future(first)  # pretend every flight is covered already
    params = SeedParams(verified_email=MINE)
    again = plan_bookings(table_fixture, NOW, params, set(), params.cap, {}, covered)
    assert all(b.traveler_email != MINE for b in again)


def test_covered_defaults_to_none(table_fixture):
    params = SeedParams(verified_email=MINE)
    assert plan_bookings(table_fixture, NOW, params, set(), params.cap, {}, None) == verified_plan(table_fixture)


def test_a_plan_where_one_booking_covers_both_legs(tmp_path):
    # one outbound a day, one return a day, one destination: a booking can cover an outbound and a return
    rows = [r for r in weekly_rows() if r["airport_code"] == "ATH"]
    table = make_table(tmp_path, rows)
    plan_ = plan_bookings(table, NOW, SeedParams(verified_email=MINE, horizon_days=3, cap=40), set(), 40, {})
    mine = [b for b in plan_ if b.traveler_email == MINE]
    flights = future(plan_)
    assert flights and len(mine) < len(flights)  # fewer verified bookings than flights: legs are shared


@pytest.fixture
def table_fixture(tmp_path):
    return make_table(tmp_path, weekly_rows())
