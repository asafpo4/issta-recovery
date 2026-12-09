"""The seed command: fake bookings on the real flights of the weekly table.

    uv run python -m app.seed [--horizon-days 16] [--cap 1000] [--random-seed 42]

plan_bookings() decides what to create and never touches the database.
write_bookings() stores it, one transaction per outbound flight.
"""

import argparse
import dataclasses
import logging
import math
import random
from dataclasses import dataclass
from datetime import datetime, timedelta

import httpx2
import psycopg

from app.config import SERVICE_DIR, get_settings
from app.db import connect, init_schema
from app.hotel import HotelError, ensure_hotel_stays, send_reservations
from app.weekly import ISRAEL, DatedFlight, WeeklyTable, load_weekly_table

# Issta holds about 10% of a narrow-body plane (about 180 seats): a block of 20 seats.
# At most 10 seeded passengers per flight, so at least half of every block stays free
# for alternatives. After the bookings, the seed sends every block to suppliers-sim.
BLOCK_SIZE = 20
MAX_BOOKED_PER_FLIGHT = 10

SPARE_NIGHTS = 11  # the longest stay: a return flight can be this many days after the last outbound day
MIN_HOURS_AHEAD = 6  # the first flight must depart more than this from now
ABROAD_DAYS = 3  # "already abroad": the outbound flew in the last 3 days
ABROAD_SHARE = 0.10  # share of the passengers that are already abroad
NIGHTS = range(4, 12)  # 4 to 11 nights between outbound and return

# A placeholder total, not a rule. The law's table 920 / 1,840 / 3,060 is the deemed
# ticket price used for the refund (agent-service, PR 4); the seed does not use it.
PRICE_PER_PERSON = 1200
PRICE_PER_NIGHT = 300

FIRST_NAMES = ["Noa", "Dan", "Maya", "Yossi", "Tamar", "Omer", "Shira", "Eitan", "Lior", "Roni"]
LAST_NAMES = ["Levi", "Cohen", "Mizrahi", "Peretz", "Katz", "Avraham", "Dahan", "Biton"]

FlightKey = tuple[str, str, datetime]  # flight number, direction, scheduled time

logger = logging.getLogger(__name__)


def flight_key(flight: DatedFlight) -> FlightKey:
    return (flight.flight_number, flight.direction, flight.scheduled_time)


@dataclass(frozen=True)
class SeedParams:
    horizon_days: int = 16
    cap: int = 1000  # passengers on active trips
    random_seed: int = 42
    verified_email: str | None = None


@dataclass(frozen=True)
class PlannedBooking:
    traveler_name: str
    traveler_email: str
    passenger_count: int
    package_price: int
    outbound: DatedFlight
    return_flight: DatedFlight


@dataclass(frozen=True)
class SeedResult:
    flights: int
    bookings: int
    passengers: int
    blocks_sent: int = 0  # seat blocks accepted by suppliers-sim
    repaired: int = 0  # old bookings that got the verified address (repair_verified_coverage)
    uncovered: int = 0  # future flights left without it: every booking of theirs has a case


Edge = tuple[int, FlightKey | None, FlightKey | None]  # booking key, outbound, return; None = needs no cover


def pick_cover(edges: list[Edge], covered: set[FlightKey]) -> set[int]:
    """The bookings that get the verified email, so every flight in the edges has one. Pure, no randomness.

    A booking is an edge between its two flights, so one booking can cover both. Greedy: take the open flights
    in a fixed order (time, number, direction); for each, take the booking that covers most open flights, then
    adds fewest second emails on a flight that is covered already, then has the lowest booking key.
    Same input, same answer: every order here is total, and no set is iterated.
    """
    covered = set(covered)  # a copy: the caller's set stays as it is
    by_flight: dict[FlightKey, list[Edge]] = {}
    for edge in edges:
        for flight in edge[1:]:
            if flight is not None:
                by_flight.setdefault(flight, []).append(edge)

    def best(edge: Edge):
        others = [flight for flight in edge[1:] if flight is not None]
        return (-sum(f not in covered for f in others), sum(f in covered for f in others), edge[0])

    picked: set[int] = set()
    for flight in sorted(by_flight, key=lambda k: (k[2], k[0], k[1])):
        if flight in covered:
            continue
        chosen = min(by_flight[flight], key=best)
        picked.add(chosen[0])
        covered.update(f for f in chosen[1:] if f is not None)
    return picked


class SupplierError(Exception):
    """suppliers-sim is unreachable or answered an error."""


def _candidate_pools(table, now, params, seeded):
    """Unseeded outbound flights: the ones still ahead, and the ones that already left."""
    ahead, abroad = [], []
    earliest = now + timedelta(hours=MIN_HOURS_AHEAD)
    left_after = now - timedelta(days=ABROAD_DAYS)
    for offset in range(-ABROAD_DAYS, params.horizon_days):
        for flight in table.flights_on(now.date() + timedelta(days=offset), "D"):
            if flight_key(flight) in seeded:
                continue
            if flight.scheduled_time > earliest:
                ahead.append(flight)
            elif left_after <= flight.scheduled_time < now:
                abroad.append(flight)
    return ahead, abroad


def _find_return(table, outbound, now, passengers, load, rng):
    """A return flight from the same place, 4 to 11 nights later, with room. None if no night works."""
    for nights in rng.sample(list(NIGHTS), len(NIGHTS)):
        day = outbound.scheduled_time.date() + timedelta(days=nights)
        options = [
            f
            for f in table.flights_on(day, "A")
            if f.airport_code == outbound.airport_code
            and f.scheduled_time > now
            and load.get(flight_key(f), 0) + passengers <= MAX_BOOKED_PER_FLIGHT
        ]
        if options:
            return nights, rng.choice(options)
    return None


def plan_bookings(
    table: WeeklyTable,
    now: datetime,
    params: SeedParams,
    seeded: set[FlightKey],
    passengers_left: int,
    load: dict[FlightKey, int],
    covered: set[FlightKey] | None = None,
) -> list[PlannedBooking]:
    """Decide the bookings to create. Same inputs and same random seed give the same plan.

    covered: flights that already have a booking with the verified email (default none)."""
    rng = random.Random(params.random_seed)
    load = dict(load)  # booked passengers per flight; this function adds to its own copy
    ahead, abroad = _candidate_pools(table, now, params, seeded)
    abroad_budget = round(passengers_left * ABROAD_SHARE)
    plan: list[PlannedBooking] = []

    for flights, pool_left in ((ahead, passengers_left - abroad_budget), (abroad, abroad_budget)):
        if not flights:
            continue
        target = min(MAX_BOOKED_PER_FLIGHT, math.ceil(pool_left / len(flights)))
        for flight in flights:
            booked = 0
            while booked < target and pool_left > 0:
                passengers = min(rng.choices([1, 2, 3, 4], weights=[2, 4, 2, 2])[0], target - booked, pool_left)
                found = _find_return(table, flight, now, passengers, load, rng)
                if found is None:
                    break  # this flight gets no more bookings
                nights, return_flight = found
                first = rng.choice(FIRST_NAMES)
                last = rng.choice(LAST_NAMES)
                email = f"{first}.{last}{rng.randint(10, 99)}@example.com".lower()
                plan.append(
                    PlannedBooking(
                        traveler_name=f"{first} {last}",
                        traveler_email=email,
                        passenger_count=passengers,
                        package_price=passengers * (PRICE_PER_PERSON + PRICE_PER_NIGHT * nights),
                        outbound=flight,
                        return_flight=return_flight,
                    )
                )
                booked += passengers
                pool_left -= passengers
                load[flight_key(flight)] = load.get(flight_key(flight), 0) + passengers
                load[flight_key(return_flight)] = load.get(flight_key(return_flight), 0) + passengers
    if params.verified_email:
        plan = _give_verified_email(plan, now, params.verified_email, covered or set())
    return plan


def _give_verified_email(plan, now, verified_email, covered):
    """Swap the fake email for the verified one on the bookings pick_cover chooses.

    Only a future flight needs cover: a traveler already abroad has a past outbound, so only the return counts."""
    edges = [
        (i, *(flight_key(f) if f.scheduled_time > now else None for f in (b.outbound, b.return_flight)))
        for i, b in enumerate(plan)
    ]
    picked = pick_cover(edges, covered)
    return [dataclasses.replace(b, traveler_email=verified_email) if i in picked else b for i, b in enumerate(plan)]


def sold_per_flight(conn: psycopg.Connection) -> dict[FlightKey, int]:
    """Booked passengers on each flight (outbound and return segments both count).

    A cancelled segment uses no seat, so it does not count (step 5.4; before, every segment counted). Why: a
    refund must free the return seats, and a traveler moved to another flight is counted there, not twice.
    The block of a cancelled flight stays cancelled at the supplier: the PUT never touches cancelled_at.
    """
    return {
        (number, direction, when): int(total)
        for number, direction, when, total in conn.execute(
            """
            SELECT f.flight_number, f.direction, f.scheduled_time, SUM(b.passenger_count)
            FROM segment s
            JOIN booking b ON b.id = s.booking_id
            JOIN flight f ON f.id = s.flight_id
            WHERE s.status <> 'cancelled'
            GROUP BY f.id
            """
        )
    }


def all_flights_in_horizon(table: WeeklyTable, now: datetime, horizon_days: int) -> list[DatedFlight]:
    """Every dated flight, D and A, that a seeded booking could use, with or without bookings."""
    flights = []
    for offset in range(-ABROAD_DAYS, horizon_days + SPARE_NIGHTS):
        flights.extend(table.flights_on(now.date() + timedelta(days=offset)))
    return flights


def send_blocks(
    flights: list[DatedFlight],
    sold: dict[FlightKey, int],
    supplier_url: str,
    client: httpx2.Client,
) -> int:
    """One PUT with the absolute numbers of every flight. Same input, same request."""
    blocks = [
        {
            "flight_number": f.flight_number,
            "direction": f.direction,
            "airport_code": f.airport_code,
            "scheduled_time": f.scheduled_time.isoformat(),
            "total": BLOCK_SIZE,
            "sold": sold.get(flight_key(f), 0),
        }
        for f in flights
    ]
    try:
        response = client.put(f"{supplier_url.rstrip('/')}/seat-blocks", json={"blocks": blocks})
    except httpx2.HTTPError as exc:
        raise SupplierError(f"suppliers-sim is unreachable at {supplier_url}: {exc}") from exc
    if response.status_code != 200:
        raise SupplierError(f"suppliers-sim answered {response.status_code}: {response.text[:200]}")
    return response.json()["received"]


# The bookings that count for the verified address: ACTIVE, on a segment that is not cancelled, on a future flight
# that has no disruption yet (a disrupted flight can never be cancelled again, so it needs no cover).
LIVE_SEGMENTS = """
    FROM segment s
    JOIN booking b ON b.id = s.booking_id AND b.status = 'ACTIVE'
    JOIN flight f ON f.id = s.flight_id
    WHERE s.status <> 'cancelled' AND f.scheduled_time > %s
      AND NOT EXISTS (SELECT 1 FROM disruption d WHERE d.flight_id = f.id)
"""


def _same_address(verified_email: str) -> str:
    """The form compared in SQL: lower(trim(email)), the same rule as app/email.py."""
    return verified_email.strip().lower()


def read_state(conn: psycopg.Connection, now: datetime, verified_email: str | None = None):
    """What the database already holds: seeded flights, active passengers, load per flight, covered flights.

    covered: the future flights that already have a live booking with the verified address (empty without one)."""
    seeded = {
        (number, direction, when)
        for number, direction, when in conn.execute(
            "SELECT flight_number, direction, scheduled_time FROM flight WHERE seeded_at IS NOT NULL"
        )
    }
    active = conn.execute(
        """
        SELECT COALESCE(SUM(b.passenger_count), 0)
        FROM booking b
        JOIN segment s ON s.booking_id = b.id AND s.leg = 'return'
        JOIN flight f ON f.id = s.flight_id
        WHERE b.status = 'ACTIVE' AND f.scheduled_time > %s
        """,
        (now,),
    ).fetchone()[0]
    load = sold_per_flight(conn)
    covered: set[FlightKey] = set()
    if verified_email:
        covered = {
            (number, direction, when)
            for number, direction, when in conn.execute(
                "SELECT DISTINCT f.flight_number, f.direction, f.scheduled_time "
                + LIVE_SEGMENTS
                + " AND lower(trim(b.traveler_email)) = %s",
                (now, _same_address(verified_email)),
            )
        }
    return seeded, int(active), load, covered


def _flight_id(conn: psycopg.Connection, flight: DatedFlight) -> int:
    conn.execute(
        """
        INSERT INTO flight (flight_number, direction, airport_code, scheduled_time)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (flight_number, direction, scheduled_time) DO NOTHING
        """,
        (flight.flight_number, flight.direction, flight.airport_code, flight.scheduled_time),
    )
    return conn.execute(
        "SELECT id FROM flight WHERE flight_number = %s AND direction = %s AND scheduled_time = %s",
        (flight.flight_number, flight.direction, flight.scheduled_time),
    ).fetchone()[0]


def _write_flight(conn: psycopg.Connection, bookings: list[PlannedBooking], now: datetime) -> bool:
    """One outbound flight with all its bookings in one transaction. False if already seeded."""
    conn.commit()  # end any open read transaction, so the next block is a real transaction
    with conn.transaction():
        outbound_id = _flight_id(conn, bookings[0].outbound)
        claimed = conn.execute(
            "UPDATE flight SET seeded_at = %s WHERE id = %s AND seeded_at IS NULL RETURNING id",
            (now, outbound_id),
        ).fetchone()
        if claimed is None:
            return False  # another run seeded this flight first
        for b in bookings:
            booking_id = conn.execute(
                """
                INSERT INTO booking (traveler_name, traveler_email, passenger_count, package_price)
                VALUES (%s, %s, %s, %s) RETURNING id
                """,
                (b.traveler_name, b.traveler_email, b.passenger_count, b.package_price),
            ).fetchone()[0]
            return_id = _flight_id(conn, b.return_flight)  # a return flight never gets seeded_at
            for leg, flight_id in (("outbound", outbound_id), ("return", return_id)):
                conn.execute(
                    "INSERT INTO segment (booking_id, flight_id, leg) VALUES (%s, %s, %s)",
                    (booking_id, flight_id, leg),
                )
    return True


def write_bookings(conn: psycopg.Connection, plan: list[PlannedBooking], now: datetime) -> SeedResult:
    by_outbound: dict[FlightKey, list[PlannedBooking]] = {}
    for b in plan:
        by_outbound.setdefault(flight_key(b.outbound), []).append(b)

    flights = bookings = passengers = 0
    for group in by_outbound.values():
        if _write_flight(conn, group, now):
            flights += 1
            bookings += len(group)
            passengers += sum(b.passenger_count for b in group)
    return SeedResult(flights, bookings, passengers)


def repair_verified_coverage(conn: psycopg.Connection, now: datetime, verified_email: str | None) -> tuple[int, int]:
    """Give the verified address to old bookings, so every future flight with a booking has one. (changed, skipped).

    Only a booking with no case is a candidate, so a traveler who got a notification is never touched. Add-only:
    no address is taken away. skipped = future flights still without it, because every booking of theirs has a
    case. Same data, same answer (pick_cover), and a second run finds nothing to do. Logs counts, never an address.
    """
    if not verified_email:
        logger.info("repair: skipped, no verified address is set")
        return 0, 0
    mine = _same_address(verified_email)
    conn.commit()  # end any open read, so the changes below are one transaction
    with conn.transaction():
        rows = conn.execute(
            """
            SELECT b.id, f.flight_number, f.direction, f.scheduled_time,
                   EXISTS (SELECT 1 FROM case_ c WHERE c.booking_id = b.id),
                   lower(trim(b.traveler_email)) = %s
            """
            + LIVE_SEGMENTS,
            (mine, now),
        ).fetchall()
        needs: set[FlightKey] = set()
        covered: set[FlightKey] = set()
        legs: dict[int, list[FlightKey]] = {}
        for booking_id, number, direction, when, has_case, is_mine in rows:
            key = (number, direction, when)
            needs.add(key)
            if is_mine:
                covered.add(key)
            elif not has_case:
                legs.setdefault(booking_id, []).append(key)
        edges = [(i, *(sorted(keys, key=lambda k: (k[2], k[0], k[1])) + [None, None])[:2]) for i, keys in legs.items()]
        picked = sorted(pick_cover(edges, covered))
        changed = 0
        if picked:
            # The same test again in the UPDATE: a case may have opened since the read.
            changed = conn.execute(
                "UPDATE booking SET traveler_email = %s WHERE id = ANY(%s) "
                "AND NOT EXISTS (SELECT 1 FROM case_ c WHERE c.booking_id = booking.id)",
                (verified_email, picked),
            ).rowcount
        for booking_id in picked:
            covered.update(legs[booking_id])
    skipped = len(needs - covered)
    logger.info(
        "repair: %d bookings got the verified address, %d flights left uncovered (all their bookings have cases)",
        changed,
        skipped,
    )
    return changed, skipped


def seed(
    conn: psycopg.Connection,
    table: WeeklyTable,
    now: datetime,
    params: SeedParams,
    supplier_url: str,
    client: httpx2.Client,
) -> SeedResult:
    seeded, active, load, covered = read_state(conn, now, params.verified_email)
    plan = plan_bookings(table, now, params, seeded, max(params.cap - active, 0), load, covered)
    written = write_bookings(conn, plan, now)  # first the bookings, then the repair, then the blocks
    conn.commit()  # a new read, so the sold counts include what was just written
    # The repair has its own transaction and comes before the supplier step: a supplier failure cannot stop it.
    repaired, uncovered = repair_verified_coverage(conn, now, params.verified_email)
    written = dataclasses.replace(written, repaired=repaired, uncovered=uncovered)
    conn.commit()
    sent = send_blocks(
        all_flights_in_horizon(table, now, params.horizon_days),
        sold_per_flight(conn),
        supplier_url,
        client,
    )  # always, even when no new booking was written
    return dataclasses.replace(written, blocks_sent=sent)


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed fake bookings on the real weekly flights.")
    parser.add_argument("--horizon-days", type=int, default=16)
    parser.add_argument("--cap", type=int, default=1000, help="passengers on active trips")
    parser.add_argument("--random-seed", type=int, default=42)
    parser.add_argument("--fixture", default=str(SERVICE_DIR / "fixtures" / "flights.json"))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")  # the repair line goes to the journal

    params = SeedParams(
        horizon_days=args.horizon_days,
        cap=args.cap,
        random_seed=args.random_seed,
        verified_email=get_settings().ses_verified_to or None,
    )
    table = load_weekly_table(args.fixture)
    settings = get_settings()
    try:
        with connect() as conn, httpx2.Client(timeout=30) as client:
            init_schema(conn)
            result = seed(conn, table, datetime.now(ISRAEL), params, settings.suppliers_url, client)
            conn.commit()  # end the last read, so the next blocks are real transactions
            ensure_hotel_stays(conn)
            reservations = send_reservations(conn, settings.suppliers_url, client)
    except (SupplierError, HotelError) as exc:
        # The bookings are already stored; run the seed again once suppliers-sim is up.
        raise SystemExit(f"Seed stopped: {exc}\nThe bookings are saved. Run the seed again; it is safe.")
    print(
        f"Seeded {result.flights} outbound flights: {result.bookings} bookings, "
        f"{result.passengers} passengers (horizon {params.horizon_days} days, cap {params.cap}). "
        f"Seat blocks sent: {result.blocks_sent}. Hotel reservations sent: {reservations}."
    )


if __name__ == "__main__":
    main()
