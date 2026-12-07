"""Who has the most to lose: the money side of the allocation. Pure code.

cost of a choice = hotel cost + compensation.
stake of a booking = the cost of its cheapest candidate that costs MORE than its best one, minus the cost of the
best one (if none costs more, the cost of getting no flight instead). The highest stake chooses first.

Compensation counts as 0 or the full amount here, never half: half compensation (section 6(b)) changes only the
amount the traveler gets, never the order (PR 9).
"""

from decimal import Decimal

from app.allocation import FlightKey
from app.jobs import CaseInfo, Job
from app.llm_allocation import CandidateFacts, CaseFacts, flight_key
from app.ranking import RankedCandidate
from app.rules.cancellation import ISRAEL_TZ, CancellationAmounts
from app.rules.hotel import HotelOutcome, outcome_for_flight, outcome_for_refund


def delayed_hotel_outcome(job: Job, case: CaseInfo) -> HotelOutcome:
    """The hotel if this booking flies its own flight at the new time (case.hotel must exist). This flight is
    always offered, so when no night would be left the stay is cancelled and the unused nights are paid back."""
    outcome = outcome_for_flight(case.hotel, case.leg, job.new_time, job.flight.scheduled_time, job.notice_at)
    return outcome or outcome_for_refund(case.hotel, case.leg, job.notice_at)


def hotel_outcome(job: Job, case: CaseInfo, candidate: RankedCandidate) -> HotelOutcome | None:
    """None for a flight-only booking."""
    if case.hotel is None:
        return None
    if job.is_delayed_flight(candidate.block):
        return delayed_hotel_outcome(job, case)
    return outcome_for_flight(
        case.hotel, case.leg, candidate.block.scheduled_time, job.flight.scheduled_time, job.notice_at
    )


def priority_compensation(candidate: RankedCandidate) -> Decimal:
    """0 for an exempt flight, else the full amount (a half amount is doubled back)."""
    return candidate.compensation_amount * (2 if candidate.half else 1)


def choice_cost(job: Job, case: CaseInfo, candidate: RankedCandidate) -> Decimal:
    outcome = hotel_outcome(job, case, candidate)
    return priority_compensation(candidate) + (outcome.cost if outcome else Decimal(0))


def sort_by_cost(job: Job, case: CaseInfo, candidates: list[RankedCandidate]) -> list[RankedCandidate]:
    """Cheapest first. sorted() is stable, so equal costs keep the legal ranking."""
    return sorted(candidates, key=lambda candidate: choice_cost(job, case, candidate))


def case_facts(job: Job, case: CaseInfo, amounts: CancellationAmounts, delayed: bool = False) -> CaseFacts:
    """What this booking costs if it gets no replacement flight.

    Cancellation: it takes the refund (the stay is cancelled or, for a return flight, unchanged) and the full
    compensation. Delay: it still has its delayed flight, so only what that new time does to the hotel counts.
    delayed (a delay of 8h or more whose own flight is offered): that flight's hotel outcome, and still the full
    compensation.
    """
    stay = case.hotel
    hotel_cost = Decimal(0)
    if stay is not None:
        outcome = None
        if delayed:
            outcome = delayed_hotel_outcome(job, case)
        elif job.type == "DELAY_5H":
            outcome = outcome_for_flight(stay, case.leg, job.new_time, job.flight.scheduled_time, job.notice_at)
        if outcome is None:
            outcome = outcome_for_refund(stay, case.leg, job.notice_at)
        hotel_cost = outcome.cost
    free = stay is None or job.notice_at.astimezone(ISRAEL_TZ).date() <= stay.free_cancel_until
    return CaseFacts(
        free_cancel=free,
        no_flight_cost=hotel_cost + amounts.compensation_amount,  # a delay owes no compensation
        no_flight_hotel_cost=hotel_cost,
    )


def stake(
    job: Job, case: CaseInfo, candidates: list[RankedCandidate], amounts: CancellationAmounts, delayed: bool = False
) -> Decimal:
    """candidates must be sorted by cost."""
    if not candidates:
        return Decimal(0)  # it competes for no flight
    costs = [choice_cost(job, case, candidate) for candidate in candidates]
    dearer = next((cost for cost in costs if cost > costs[0]), None)
    if dearer is None:
        dearer = case_facts(job, case, amounts, delayed).no_flight_cost
    return dearer - costs[0]


def add_costs(
    facts: dict[tuple[int, FlightKey], CandidateFacts],
    ranked: dict[int, list[RankedCandidate]],
    hotel: dict[tuple[int, FlightKey], HotelOutcome],
) -> dict[tuple[int, FlightKey], CandidateFacts]:
    """The facts for the model and the totals, with the money of each candidate."""
    result = {}
    for case_id, candidates in ranked.items():
        for candidate in candidates:
            key = (case_id, flight_key(candidate))
            money = {"compensation": priority_compensation(candidate)}
            outcome = hotel.get(key)  # None: a flight-only booking
            if outcome is not None:
                money.update(nights_lost=outcome.nights_lost, extra_nights=outcome.extra_nights,
                             hotel_cost=outcome.cost)
            result[key] = facts[key].model_copy(update=money)
    return result
