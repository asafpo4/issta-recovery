"""The job handler: turns one job (one cancelled flight) into the offers of every case, and posts them.

Steps (the spec's flow, in code, no model yet):
  1. distance of the flight's airport -> tier;  2. CONTACT cases get an empty list;
  3. one search for nearby seat blocks;  4. per OPEN case: amounts, candidates, ranking;
  5. allocate, then hold the seats;  6. post the offers of each case, in case id order.

Failures:
  - UnknownAirport or AmountsNotFound: the refund amount is unknown, so every OPEN case gets an empty list
    (trips-service makes it CONTACT) and no seat is searched or held.
  - SupplierError or TripsError leave the handler. The consumer keeps the message and the queue delivers it
    again. Holds already made stay held (PR 10 open item); a case already stored answers 200 duplicate.
The log has ids and counts only: never the key, a URL, an answer body or a flight number.
"""

import logging
from collections.abc import Callable
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from functools import partial

import httpx2

from app.allocation import allocate, build_problem
from app.candidates import fetch_nearby_blocks, find_candidates
from app.config import Settings
from app.holding import CaseHolds, hold_allocation
from app.jobs import CaseInfo, Job
from app.ranking import rank_candidates
from app.rules.amounts import AmountsNotFound, AmountsTable
from app.rules.cancellation import CancellationAmounts, cancellation_amounts
from app.rules.distances import DistanceTable, UnknownAirport
from app.rules.tiers import distance_tier
from app.suppliers import hold_seats
from app.trips import AlternativePayload, Offer, RefundPayload, post_offers

logger = logging.getLogger(__name__)

# Law 3(b)(2) and spec lines 20 and 31: a cause in the outbound flight refunds the whole ticket,
# a cause in the return flight refunds half of it. The compensation is not changed by the leg.
LEG_FACTOR = {"outbound": Decimal(1), "return": Decimal("0.5")}


def refund_offer(case: CaseInfo, amounts: CancellationAmounts, held: CaseHolds) -> RefundPayload:
    """The refund of a case. Its compensation follows the alternatives actually held (spec line 66):
    0 if ANY held alternative is exempt, else the band's full amount (0 for notice of 14 days or more).
    Half compensation (section 6(b)) is PR 9."""
    refund = (amounts.refund_amount * LEG_FACTOR[case.leg]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    exempt_held = any(option.candidate.exempt for option in held.options)
    compensation = Decimal(0) if exempt_held else amounts.compensation_amount
    return RefundPayload(refund_amount=refund, compensation_amount=compensation)


def alternative_offers(held: CaseHolds) -> list[Offer]:
    return [
        AlternativePayload(
            flight_number=option.candidate.block.flight_number,
            direction=option.candidate.block.direction,
            airport_code=option.candidate.block.airport_code,
            scheduled_time=option.candidate.block.scheduled_time,
            hold_id=option.hold_id,
            compensation_amount=option.candidate.compensation_amount,
            expires_at=option.expires_at,
        )
        for option in held.options
    ]


def make_handler(
    settings: Settings,
    suppliers_client: httpx2.Client,
    trips_client: httpx2.Client,
    distances: DistanceTable,
    amounts_table: AmountsTable,
    clock: Callable[[], datetime],
) -> Callable[[Job], None]:
    """Returns the function the consumer calls for each job. Everything it needs is passed in, so tests
    can give it fake clients and a fixed clock."""
    key = settings.internal_key.get_secret_value()

    def post(job: Job, case: CaseInfo, offers: list[Offer]) -> None:
        # The request id is the same for every try of the same case, so trips-service logs can be matched.
        post_offers(trips_client, key, case.case_id, offers, f"d{job.disruption_id}-c{case.case_id}")

    def handle(job: Job) -> None:
        now = clock()
        contact = sorted((c for c in job.cases if c.status == "CONTACT"), key=lambda c: c.case_id)
        open_cases = sorted((c for c in job.cases if c.status == "OPEN"), key=lambda c: c.case_id)
        logger.info("job started: disruption %s, %s open cases, %s contact cases",
                    job.disruption_id, len(open_cases), len(contact))

        for case in contact:  # no planning and no holds: trips-service sends the contact email
            post(job, case, [])
        if not open_cases:
            return

        try:
            tier = distance_tier(distances.km(job.flight.airport_code))
            amounts = {
                c.case_id: cancellation_amounts(c.passenger_count, tier, job.notice_at, job.flight.scheduled_time,
                                                amounts_table)
                for c in open_cases
            }
        except (UnknownAirport, AmountsNotFound) as exc:
            logger.warning("amounts unknown (%s): disruption %s, %s open cases get no offers",
                           type(exc).__name__, job.disruption_id, len(open_cases))
            for case in open_cases:
                post(job, case, [])
            return

        blocks = fetch_nearby_blocks(suppliers_client, job.flight, now)  # once per job
        ranked = {
            c.case_id: rank_candidates(
                job.flight, find_candidates(job.flight, c.passenger_count, blocks, now), amounts[c.case_id])
            for c in open_cases
        }
        allocation = allocate(build_problem(open_cases, ranked))
        result = hold_allocation(allocation, open_cases, ranked, partial(hold_seats, suppliers_client), now)

        by_id = {c.case_id: c for c in open_cases}
        for held in result.cases:  # sorted by case id
            case = by_id[held.case_id]
            post(job, case, alternative_offers(held) + [refund_offer(case, amounts[case.case_id], held)])
        logger.info("job done: disruption %s, %s holds", job.disruption_id,
                    sum(len(h.options) for h in result.cases))

    return handle
