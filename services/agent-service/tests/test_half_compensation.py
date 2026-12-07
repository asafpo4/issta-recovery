"""PR 9.6: half compensation, law section 6(b). Table-driven. No network, no AWS, no model."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.holding import CaseHolds, HeldOption
from app.job_graph import alternative_offers, refund_offer
from app.jobs import CaseInfo
from app.ranking import rank_candidates
from app.rules.amounts import AmountsTable, TierAmounts
from app.rules.cancellation import cancellation_amounts
from app.rules.delay import delay_amounts
from app.rules.tiers import distance_tier
from app.trips import post_offers
from helpers import CANCELLED_TIME, cancelled_flight, seat_block

HOUR = timedelta(hours=1)
MINUTE = timedelta(minutes=1)
TABLE = AmountsTable({(2026, t): TierAmounts(refund=Decimal("100"), compensation=Decimal("1490")) for t in (1, 2, 3)})
UNDER_7, FROM_7_TO_14, FROM_14 = timedelta(days=3), timedelta(days=10), timedelta(days=20)
FULL, HALF, NONE = Decimal("1490"), Decimal("745"), Decimal("0")


def amounts(km, notice=UNDER_7, passengers=1):
    tier = distance_tier(Decimal(km))
    return cancellation_amounts(passengers, tier, CANCELLED_TIME - notice, CANCELLED_TIME, TABLE)


def one(shift, km, notice=UNDER_7):
    [result] = rank_candidates(cancelled_flight(), [seat_block(when=CANCELLED_TIME + shift)], amounts(km, notice))
    return result


@pytest.mark.parametrize(
    "km,notice,shift,compensation,half",
    [
        # under 7 days: exempt from 1h earlier to 2h later
        (2000, UNDER_7, 2 * HOUR, NONE, False),
        (2000, UNDER_7, 2 * HOUR + MINUTE, FULL, False),
        (2001, UNDER_7, 2 * HOUR + MINUTE, HALF, True),
        (2001, UNDER_7, 3 * HOUR, HALF, True),
        (2001, UNDER_7, 3 * HOUR + MINUTE, FULL, False),
        (4500, UNDER_7, 3 * HOUR + MINUTE, FULL, False),
        (4501, UNDER_7, 3 * HOUR + MINUTE, HALF, True),
        (4501, UNDER_7, 4 * HOUR, HALF, True),
        (4501, UNDER_7, 4 * HOUR + MINUTE, FULL, False),
        # an earlier arrival counts as no delay
        (2000, UNDER_7, -HOUR, NONE, False),
        (2000, UNDER_7, -HOUR - MINUTE, HALF, True),
        (4501, UNDER_7, -20 * HOUR, HALF, True),
        # 7 to 14 days: exempt from 2h earlier to 4h later
        (2000, FROM_7_TO_14, -2 * HOUR, NONE, False),
        (2000, FROM_7_TO_14, -2 * HOUR - MINUTE, HALF, True),
        (4501, FROM_7_TO_14, 4 * HOUR, NONE, False),
        (4501, FROM_7_TO_14, 4 * HOUR + MINUTE, FULL, False),
        # 14 days or more: nothing is owed, so nothing is halved
        (2000, FROM_14, -20 * HOUR, NONE, False),
        (4501, FROM_14, 20 * HOUR, NONE, False),
    ],
)
def test_half_compensation_boundaries(km, notice, shift, compensation, half):
    result = one(shift, km, notice)

    assert (result.compensation_amount, result.half) == (compensation, half)
    assert result.exempt is (compensation == NONE)


def test_half_is_of_the_amount_of_all_passengers():
    [result] = rank_candidates(
        cancelled_flight(), [seat_block(when=CANCELLED_TIME + 3 * HOUR)], amounts(3000, passengers=3)
    )

    assert result.compensation_amount == Decimal("2235.00")


def test_a_delay_never_halves():
    delay = delay_amounts(1, 3, CANCELLED_TIME, TABLE)
    [result] = rank_candidates(cancelled_flight(), [seat_block(when=CANCELLED_TIME - 20 * HOUR)], delay)

    assert result.half is False
    assert result.compensation_amount == 0


def ranked_three():
    exempt = seat_block(when=CANCELLED_TIME + 2 * HOUR, number="1")
    half = seat_block(when=CANCELLED_TIME - 23 * HOUR, number="2")  # another day, half
    full = seat_block(when=CANCELLED_TIME + 5 * HOUR, number="3")  # same day, full
    return rank_candidates(cancelled_flight(), [full, half, exempt], amounts(3000))


def by_number(ranked):
    return {r.block.flight_number: r for r in ranked}


def test_ranking_is_none_then_same_day_full_then_another_day_half():
    # Spec order first: the same-day full flight beats the other-day half flight.
    assert [r.block.flight_number for r in ranked_three()] == ["1", "3", "2"]


def test_a_half_flight_on_another_day_never_beats_a_full_one_on_the_same_day():
    result = by_number(ranked_three())

    assert result["2"].half is True and result["3"].half is False
    assert result["3"].same_day is True and result["2"].same_day is False


def case(leg="outbound"):
    return CaseInfo(case_id=1, booking_id=1, passenger_count=1, package_price="1000.00", status="OPEN", leg=leg)


def held(*candidates):
    expires = datetime(2026, 12, 6, tzinfo=timezone.utc)
    return CaseHolds(1, tuple(HeldOption(c, i, expires) for i, c in enumerate(candidates, start=1)))


def test_the_offers_say_which_alternative_is_half_and_the_refund_stays_full():
    result = by_number(ranked_three())
    half, full = result["2"], result["3"]
    options = held(half, full)

    offers = alternative_offers(options)

    assert [o.half_compensation for o in offers] == [True, False]
    assert refund_offer(case(), amounts(3000), options).compensation_amount == FULL


class Recorder:
    def post(self, url, json, headers):
        self.body = json
        return type("R", (), {"status_code": 201, "content": b'{"status":"stored"}'})()


def test_only_a_halved_offer_carries_the_flag_on_the_wire():
    result = by_number(ranked_three())
    half, full = result["2"], result["3"]
    client = Recorder()

    post_offers(client, "key", 1, alternative_offers(held(half, full)), "r")

    assert client.body["offers"][0]["half_compensation"] is True
    assert "half_compensation" not in client.body["offers"][1]


# The tie-breaker: inside one group, half before full. Same day and the rest are both checked.


def test_an_earlier_half_flight_does_not_rank_above_a_closer_later_full_flight():
    # Both are outside the same day, so they share a group. The half flight leaves 46h earlier (half: an earlier
    # arrival is no delay); the full flight leaves 20h later (full). The order is by shift only.
    half = seat_block(when=CANCELLED_TIME - 46 * HOUR, number="H")
    full = seat_block(when=CANCELLED_TIME + 20 * HOUR, number="F")

    ranked = rank_candidates(cancelled_flight(), [half, full], amounts(3000))

    assert [r.block.flight_number for r in ranked] == ["F", "H"]
    assert {r.block.flight_number: r.half for r in ranked} == {"H": True, "F": False}


def test_an_earlier_half_flight_does_not_rank_above_a_closer_later_full_flight():
    # Both are outside the same day, so they share a group. The half flight leaves 46h earlier (half: an earlier
    # arrival is no delay); the full flight leaves 20h later (full). The order is by shift only.
    half = seat_block(when=CANCELLED_TIME - 46 * HOUR, number="H")
    full = seat_block(when=CANCELLED_TIME + 20 * HOUR, number="F")

    ranked = rank_candidates(cancelled_flight(), [half, full], amounts(3000))

    assert [r.block.flight_number for r in ranked] == ["F", "H"]
    assert {r.block.flight_number: r.half for r in ranked} == {"H": True, "F": False}

