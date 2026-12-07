-- Tables of suppliers-sim. No schema prefix: init_schema() sets the search_path first.
-- Every statement uses IF NOT EXISTS, so running this file again changes nothing.

-- One Issta seat block on one dated flight.
-- Identity = number + direction + scheduled time (never number + date).
-- sold = seats already taken by seeded bookings (set by trips-service, absolute number).
-- held = seats kept for a traveler who has not chosen yet (changed only by the hold endpoints).
-- cancelled_at = the moment the airline cancelled the flight (NULL = the flight flies).
-- It is also the notice moment sent to trips-service, and is never overwritten.
-- The CHECK seat_block_seats_ck is the seat safety rule: the database refuses to
-- hold or sell more seats than the block has, even for two requests at the same moment.
CREATE TABLE IF NOT EXISTS seat_block (
    id             bigserial   PRIMARY KEY,
    flight_number  text        NOT NULL,
    direction      text        NOT NULL CHECK (direction IN ('D', 'A')),  -- D = departs Ben Gurion
    airport_code   text        NOT NULL,
    scheduled_time timestamptz NOT NULL,
    total          integer     NOT NULL CHECK (total > 0),
    sold           integer     NOT NULL DEFAULT 0,
    held           integer     NOT NULL DEFAULT 0,
    cancelled_at   timestamptz,
    UNIQUE (flight_number, direction, scheduled_time),
    CHECK (sold BETWEEN 0 AND total),
    CHECK (held >= 0),
    CONSTRAINT seat_block_seats_ck CHECK (sold + held <= total)
);

-- private: the block of a flight delayed 8h or more, kept for its own passengers. The search never shows it,
-- so a job of another flight cannot take its seats.
ALTER TABLE seat_block ADD COLUMN IF NOT EXISTS private boolean NOT NULL DEFAULT false;

-- A hold: seats kept on one flight for one case.
-- UNIQUE (case_id, seat_block_id) is the idempotency key: the same case asking
-- for the same flight again gets the same hold.
-- A hold past expires_at is released by POST /seat-holds/expire (trips-service calls it).
CREATE TABLE IF NOT EXISTS seat_hold (
    id            bigserial   PRIMARY KEY,
    seat_block_id bigint      NOT NULL REFERENCES seat_block (id),
    case_id       text        NOT NULL,
    passengers    integer     NOT NULL CHECK (passengers > 0),
    status        text        NOT NULL DEFAULT 'HELD' CHECK (status IN ('HELD', 'CONFIRMED', 'RELEASED')),
    created_at    timestamptz NOT NULL DEFAULT now(),
    expires_at    timestamptz NOT NULL,
    UNIQUE (case_id, seat_block_id)
);

-- One hotel reservation per booking. original_* never change, so "before and after" can be shown.
CREATE TABLE IF NOT EXISTS hotel_reservation (
    booking_id         bigint  PRIMARY KEY,
    original_check_in  date    NOT NULL,
    original_check_out date    NOT NULL,
    check_in           date    NOT NULL,
    check_out          date    NOT NULL,
    late_arrival       boolean NOT NULL DEFAULT false,
    status             text    NOT NULL DEFAULT 'BOOKED' CHECK (status IN ('BOOKED', 'CANCELLED')),
    CHECK (check_out > check_in)
);
