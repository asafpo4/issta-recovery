"""The cost of a choice, the sorting by cost and the stake: pure functions."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.priority import case_facts, choice_cost, sort_by_cost, stake
from app.ranking import RankedCandidate
from app.rules.amounts import load_amounts
from app.rules.cancellation import cancellation_amounts
from helpers import seat_block
from test_hotel_priority import case, job

JOB = job(case(1, free=False), case(2, free=True), case(3))
NON_REFUNDABLE, FREE, FLIGHT_ONLY = JOB.cases
SCHEDULED = datetime(2026, 12, 22, 7, tzinfo=timezone.utc)


def candidate(hours, compensation=0, number="9002"):
    return RankedCandidate(block=seat_block(when=SCHEDULED + timedelta(hours=hours), number=number),
                           compensation_amount=Decimal(compensation), exempt=compensation == 0, same_day=hours < 12,
                           departure_shift=timedelta(hours=hours))


SAME_DAY, NEXT_DAY = candidate(5), candidate(24, number="9003")


@pytest.mark.parametrize(
    "booking, option, cost",
    [
        (NON_REFUNDABLE, SAME_DAY, 0),
        (NON_REFUNDABLE, NEXT_DAY, 600),
        (FREE, NEXT_DAY, 0),
        (FLIGHT_ONLY, NEXT_DAY, 0),
        (FLIGHT_ONLY, candidate(24, 1530), 1530),
        (NON_REFUNDABLE, candidate(24, 765), 1365),
    ],
)
def test_cost_is_hotel_plus_compensation(booking, option, cost):
    assert choice_cost(JOB, booking, option) == Decimal(cost)


def test_cheapest_first_and_equal_costs_keep_the_legal_order():
    legal = [candidate(30, number="A"), candidate(5, number="B"), candidate(6, number="C")]

    assert [c.block.flight_number for c in sort_by_cost(JOB, NON_REFUNDABLE, legal)] == ["B", "C", "A"]
    assert [c.block.flight_number for c in sort_by_cost(JOB, FREE, legal)] == ["A", "B", "C"]


def amounts_for(notice_days=20):
    return cancellation_amounts(2, 1, SCHEDULED - timedelta(days=notice_days), SCHEDULED, load_amounts())


@pytest.mark.parametrize(
    "booking, options, expected",
    [
        (NON_REFUNDABLE, [SAME_DAY, NEXT_DAY], 600),
        (NON_REFUNDABLE, [SAME_DAY, candidate(6), NEXT_DAY], 600),  # an equally cheap flight in between
        (NON_REFUNDABLE, [SAME_DAY, candidate(6)], 600),  # none costs more: compared with no flight
        (FREE, [SAME_DAY, NEXT_DAY], 0),
        (NON_REFUNDABLE, [SAME_DAY], 600),  # one candidate: compared with no flight (the refund)
        (FLIGHT_ONLY, [SAME_DAY], 0),
        (NON_REFUNDABLE, [], 0),  # nothing to compete for
    ],
)
def test_stake(booking, options, expected):
    assert stake(JOB, booking, options, amounts_for()) == Decimal(expected)


@pytest.mark.parametrize(
    "booking, free_cancel, hotel_cost, total",
    [
        (NON_REFUNDABLE, False, 600, 600 + 3060),
        (FREE, True, 0, 3060),
        (FLIGHT_ONLY, True, 0, 3060),
    ],
)
def test_no_flight_cost_of_a_cancellation_is_the_refund_penalty_plus_compensation(
    booking, free_cancel, hotel_cost, total
):
    facts = case_facts(JOB, booking, amounts_for(notice_days=3))

    assert (facts.free_cancel, facts.no_flight_hotel_cost, facts.no_flight_cost) == (free_cancel, hotel_cost, total)


def test_for_priority_a_half_compensation_counts_in_full():
    half = replace(candidate(24, 765), half=True)

    assert choice_cost(JOB, FLIGHT_ONLY, half) == Decimal(1530)
