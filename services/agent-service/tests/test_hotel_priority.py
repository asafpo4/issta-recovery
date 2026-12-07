"""Hotel facts change WHO gets WHICH flight (step 17.3). The scenario of trips-service app/scenario.py:
9002 (same day) has 2 seats, 9003 (next day) has 10. Booking A has free cancellation, booking B does not.
"""

import json
from datetime import date, datetime, timezone
from decimal import Decimal

import httpx2
import pytest

from app.allocation import AllocationCase, AllocationProblem, FlightKey, FlightSeats, allocate, check_allocation
from app.allocation_choice import choose_allocation
from app.jobs import Job
from app.llm_allocation import CandidateFacts, CaseFacts, build_prompt
from app.suppliers import SupplierError
from app.tracing import summarize_node_output
from helpers import block_json, make_job
from test_handler import FakeSuppliers, FakeTrips, build

UTC = timezone.utc


def key(number, day=22, hour=12):
    return FlightKey(flight_number=number, direction="D", scheduled_time=datetime(2026, 12, day, hour, tzinfo=UTC))


F2, F3 = key("9002"), key("9003", day=23, hour=7)


def hotel(free):
    return {"check_in": "2026-12-22", "check_out": "2026-12-27", "nightly_price": "600.00",
            "free_cancel_until": "2026-12-22" if free else "2025-12-22"}


def case(case_id, passengers=2, free=None):
    body = {"case_id": case_id, "status": "OPEN", "booking_id": case_id * 10, "passenger_count": passengers,
            "package_price": "5400.00", "leg": "outbound"}
    if free is not None:
        body["hotel"] = hotel(free)
    return body


def job(*cases, **changes):
    return Job.model_validate(make_job(
        flight={"flight_number": "9001", "direction": "D", "airport_code": "ATH",
                "scheduled_time": "2026-12-22T07:00:00Z"},
        notice_at="2026-12-02T12:00:00Z",  # 20 days: no compensation, so only the hotel differs
        cases=list(cases), **changes,
    ))


def blocks():
    return [
        block_json(flight_number="9002", scheduled_time="2026-12-22T12:00:00Z", free=2, sold=18),
        block_json(flight_number="9003", scheduled_time="2026-12-23T07:00:00Z", free=10, sold=10),
    ]


def run(settings, the_job, suppliers=None, trips=None):
    suppliers, trips = suppliers or FakeSuppliers(blocks()), trips or FakeTrips()
    build(settings, suppliers, trips)(the_job)
    return suppliers, trips


def flights(trips, case_id):
    return [o["flight_number"] for o in trips.body(case_id)["offers"] if o["kind"] == "ALTERNATIVE"]


def calls(suppliers):
    return [(c["case_id"], c["flight_number"]) for c in suppliers.hold_calls]


# ------------------------------------------------------------------ the whole job graph


def test_the_booking_that_would_pay_for_a_later_flight_gets_the_better_one(settings):
    suppliers, trips = run(settings, job(case(1, free=True), case(2, free=False)))

    assert flights(trips, 2) == ["9002", "9003"]
    assert flights(trips, 1) == ["9003"]
    assert calls(suppliers) == [("2", "9002"), ("1", "9003"), ("2", "9003")]


def test_with_the_policies_swapped_the_other_booking_gets_it(settings):
    _, trips = run(settings, job(case(1, free=False), case(2, free=True)))

    assert flights(trips, 1) == ["9002", "9003"]
    assert flights(trips, 2) == ["9003"]


def test_a_flight_only_booking_leaves_the_better_flight_to_a_hotel_booking(settings):
    _, trips = run(settings, job(case(1), case(2, free=False)))

    assert flights(trips, 2)[0] == "9002"
    assert flights(trips, 1) == ["9003"]


def test_flight_only_bookings_alone_keep_the_old_order(settings):
    _, trips = run(settings, job(case(1), case(2)))

    assert flights(trips, 1) == ["9002", "9003"]
    assert flights(trips, 2) == ["9003"]


def test_a_hold_conflict_keeps_the_priority_order(settings):
    suppliers = FakeSuppliers(blocks())
    suppliers.free[("9002", "2026-12-22T12:00:00Z")] = 0  # taken between the search and the hold

    _, trips = run(settings, job(case(1, free=True), case(2, free=False)), suppliers)

    # B is refused first. 9003 is its planned second option, so it gets it in the second pass.
    assert calls(suppliers) == [("2", "9002"), ("1", "9003"), ("2", "9003")]
    assert flights(trips, 2) == ["9003"]


class FailsOnce(FakeSuppliers):
    failed = False

    def __call__(self, request):
        if request.url.path == "/seat-holds" and not self.failed:
            self.failed = True
            raise httpx2.ConnectError("down")
        return super().__call__(request)


def test_a_retry_with_the_saved_plan_holds_in_the_same_order(settings):
    the_job = job(case(1, free=True), case(2, free=False))
    suppliers, trips = FailsOnce(blocks()), FakeTrips()
    with pytest.raises(SupplierError):
        run(settings, the_job, suppliers, trips)

    run(settings, the_job, suppliers, trips)

    assert suppliers.searches == 1  # the saved plan was used
    assert calls(suppliers) == [("2", "9002"), ("1", "9003"), ("2", "9003")]
    assert flights(trips, 2) == ["9002", "9003"]


# ------------------------------------------------------------------ the guardrail


class Answer:
    def __init__(self, *options):
        self.text = json.dumps({"cases": [{"case_id": case_id, "options": list(labels)} for case_id, labels in options]})
        self.prompts = []

    def complete(self, prompt):
        self.prompts.append(prompt)
        return self.text


def fact(hotel_cost):
    return CandidateFacts(exempt=True, same_day=True, shift_minutes=0, hotel_cost=Decimal(hotel_cost))


def no_flight(cost=0, free=False):
    return CaseFacts(free_cancel=free, no_flight_cost=Decimal(cost), no_flight_hotel_cost=Decimal(cost))


def scenario():
    """Case 1 is A (free), case 2 is B (600 on the later flight). F1 = 9002, F2 = 9003."""
    problem = AllocationProblem(
        flights=[FlightSeats(flight=F2, free=2), FlightSeats(flight=F3, free=10)],
        cases=[AllocationCase(case_id=1, passenger_count=2, candidates=[F2, F3]),
               AllocationCase(case_id=2, passenger_count=2, candidates=[F2, F3], stake=Decimal(600))],
    )
    facts = {(1, F2): fact(0), (1, F3): fact(0), (2, F2): fact(0), (2, F3): fact(600)}
    return problem, facts, {1: no_flight(free=True), 2: no_flight(600)}


def firsts(choice):
    return {c.case_id: c.options[0].flight_number for c in choice.allocation.cases if c.options}


def test_an_answer_that_costs_more_is_rejected_and_both_costs_are_kept():
    problem, facts, case_facts = scenario()

    choice = choose_allocation(problem, facts, Answer((1, ["F1"]), (2, ["F2"])), case_facts)

    assert (choice.source, choice.reason) == ("fallback", "worse_cost")
    assert firsts(choice) == {1: "9003", 2: "9002"}
    assert (choice.model_hotel_cost, choice.fallback_hotel_cost) == (600, 0)
    assert (choice.model_total_cost, choice.fallback_total_cost) == (600, 0)


def test_a_correct_answer_is_accepted():
    problem, facts, case_facts = scenario()

    choice = choose_allocation(problem, facts, Answer((2, ["F1"]), (1, ["F2"])), case_facts)

    assert (choice.source, choice.reason) == ("model", None)
    assert (choice.model_hotel_cost, choice.fallback_hotel_cost) == (0, 0)


def test_an_unusable_answer_has_no_model_costs():
    problem, facts, case_facts = scenario()

    choice = choose_allocation(problem, facts, Answer((1, ["F9"])), case_facts)

    assert choice.reason == "parse_error"
    assert (choice.model_hotel_cost, choice.model_total_cost) == (None, None)
    assert choice.fallback_total_cost == 0


def test_three_seats_an_answer_that_serves_only_the_single_passenger_is_rejected():
    problem = AllocationProblem(
        flights=[FlightSeats(flight=F2, free=3)],
        cases=[AllocationCase(case_id=1, passenger_count=3, candidates=[F2]),
               AllocationCase(case_id=2, passenger_count=1, candidates=[F2])],
    )
    facts = {(1, F2): fact(0), (2, F2): fact(0)}
    answer = Answer((1, []), (2, ["F1"]))

    choice = choose_allocation(problem, facts, answer, {1: no_flight(), 2: no_flight()})

    assert (choice.source, choice.reason) == ("fallback", "worse_coverage")
    assert firsts(choice) == {1: "9002"}


def test_more_passengers_beat_a_lower_cost():
    # 4 seats. The fallback gives them to X (most to lose, 3 passengers). The model serves Y and Z: 4 passengers.
    problem = AllocationProblem(
        flights=[FlightSeats(flight=F2, free=4)],
        cases=[AllocationCase(case_id=1, passenger_count=3, candidates=[F2], stake=Decimal(900)),
               AllocationCase(case_id=2, passenger_count=2, candidates=[F2], stake=Decimal(600)),
               AllocationCase(case_id=3, passenger_count=2, candidates=[F2], stake=Decimal(600))],
    )
    facts = {(i, F2): fact(0) for i in (1, 2, 3)}

    choice = choose_allocation(problem, facts, Answer((1, []), (2, ["F1"]), (3, ["F1"])),
                               {1: no_flight(900), 2: no_flight(600), 3: no_flight(600)})

    assert (choice.source, choice.model_total_cost, choice.fallback_total_cost) == ("model", 900, 1200)


def test_when_the_priority_order_serves_fewer_passengers_the_old_order_is_used():
    problem = AllocationProblem(
        flights=[FlightSeats(flight=F2, free=3)],
        cases=[AllocationCase(case_id=1, passenger_count=3, candidates=[F2]),
               AllocationCase(case_id=2, passenger_count=1, candidates=[F2], stake=Decimal(600))],
    )

    allocation = allocate(problem)

    assert [(c.case_id, len(c.options), c.turn) for c in allocation.cases] == [(1, 1, 0), (2, 0, 0)]
    assert check_allocation(problem, allocation) == []


# ------------------------------------------------------------------ prompt and trace


def test_the_prompt_gets_the_hotel_facts_and_lists_the_most_to_lose_first():
    problem, facts, case_facts = scenario()

    prompt = build_prompt(problem, facts, case_facts)

    data = json.loads(prompt.split("<data>\n")[1].split("\n</data>")[0])
    assert [c["case_id"] for c in data["cases"]] == [2, 1]
    assert data["cases"][0] == {
        "case_id": 2, "passengers": 2, "free_cancel": False, "no_flight_cost": 600,
        "candidates": [
            {"flight": "F1", "exempt": True, "same_day": True, "shift_minutes": 0,
             "nights_lost": 0, "extra_nights": 0, "hotel_cost": 0, "compensation": 0},
            {"flight": "F2", "exempt": True, "same_day": True, "shift_minutes": 0,
             "nights_lost": 0, "extra_nights": 0, "hotel_cost": 600, "compensation": 0},
        ],
    }
    assert "PRIORITY BETWEEN BOOKINGS" in prompt


def test_the_choose_span_gets_the_four_totals_and_nothing_per_booking():
    problem, facts, case_facts = scenario()
    choice = choose_allocation(problem, facts, Answer((1, ["F1"]), (2, ["F2"])), case_facts)

    output = summarize_node_output("choose", {"choice": choice})

    assert output == {
        "source": "fallback", "reason": "worse_cost", "attempts": 2, "cases_with_option": 2,
        "fallback_hotel_cost": 0.0, "model_hotel_cost": 600.0,
        "fallback_total_cost": 0.0, "model_total_cost": 600.0,
    }


# ------------------------------------------------------------------ a delayed flight


def test_for_a_delay_a_booking_with_no_replacement_keeps_its_flight():
    from app.priority import case_facts
    from app.rules.amounts import load_amounts
    from app.rules.delay import delay_amounts

    # Delayed 6h, from 09:00 to 15:00 Israel time: the same hotel night, so keeping the flight costs nothing.
    delayed = job(case(1, free=False), type="DELAY_5H", new_time="2026-12-22T13:00:00Z")
    amounts = delay_amounts(2, 1, delayed.flight.scheduled_time, load_amounts())

    assert case_facts(delayed, delayed.cases[0], amounts) == no_flight(0)


# ------------------------------------------------------------------ two equally cheap flights


def test_two_equally_cheap_flights_do_not_hide_what_a_booking_has_to_lose(settings):
    # 9002 and 9005 are on the same day with 2 seats each; 9003 is the next day. Only case 3 pays for 9003.
    suppliers = FakeSuppliers([
        block_json(flight_number="9002", scheduled_time="2026-12-22T12:00:00Z", free=2, sold=18),
        block_json(flight_number="9005", scheduled_time="2026-12-22T14:00:00Z", free=2, sold=18),
        block_json(flight_number="9003", scheduled_time="2026-12-23T07:00:00Z", free=10, sold=10),
    ])

    _, trips = run(settings, job(case(1, free=True), case(2, free=True), case(3, free=False)), suppliers)

    assert flights(trips, 3)[0] == "9002"
    assert flights(trips, 1)[0] == "9005"
    assert flights(trips, 2)[0] == "9003"


# ------------------------------------------------------------------ half compensation never changes the order


def test_a_half_compensation_flight_does_not_jump_ahead(settings):
    # Notice 10 days: 46h earlier pays half (section 6(b)), 20h later pays in full.
    suppliers = FakeSuppliers([
        block_json(flight_number="9006", scheduled_time="2026-12-20T09:00:00Z", free=10, sold=10),
        block_json(flight_number="9007", scheduled_time="2026-12-23T03:00:00Z", free=10, sold=10),
    ])
    the_job = job(case(1)).model_copy(update={"notice_at": datetime(2026, 12, 12, 7, tzinfo=UTC)})

    _, trips = run(settings, the_job, suppliers)

    offers = [o for o in trips.body(1)["offers"] if o["kind"] == "ALTERNATIVE"]
    assert [(o["flight_number"], o["compensation_amount"]) for o in offers] == [
        ("9007", "3060.00"),
        ("9006", "1530.00"),  # the traveler still gets the half amount
    ]
