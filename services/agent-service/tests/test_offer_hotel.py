"""Each offer carries what it does to the hotel (step 17.4)."""

from test_hotel_priority import case, job, run


def offers(trips, case_id):
    return {o.get("flight_number", "REFUND"): o.get("hotel") for o in trips.body(case_id)["offers"]}


def change(check_in, check_out, *, late=False, cancelled=False, lost=0, extra=0, returned="0.00", cost="0.00"):
    return {"check_in": check_in, "check_out": check_out, "late_arrival": late, "cancelled": cancelled,
            "nights_lost": lost, "extra_nights": extra, "returned": returned, "cost": cost}


def test_alternatives_and_the_refund_carry_the_hotel_outcome(settings):
    _, trips = run(settings, job(case(1, free=False)))

    assert offers(trips, 1) == {
        "9002": change("2026-12-22", "2026-12-27", late=True),
        "9003": change("2026-12-23", "2026-12-27", late=True, lost=1, returned="600.00", cost="600.00"),
        "REFUND": change("2026-12-22", "2026-12-27", cancelled=True, lost=5, returned="3000.00", cost="600.00"),
    }


def test_with_free_cancellation_the_traveler_gets_the_same_money_and_issta_pays_nothing(settings):
    _, trips = run(settings, job(case(1, free=True)))

    refund = offers(trips, 1)["REFUND"]
    assert (refund["returned"], refund["cost"]) == ("3000.00", "0.00")


def test_a_flight_only_booking_sends_no_hotel(settings):
    _, trips = run(settings, job(case(1)))

    assert all("hotel" not in o for o in trips.body(1)["offers"])
