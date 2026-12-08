-- Tables of trips-service. No schema prefix: init_schema() sets the search_path first.
-- Every statement uses IF NOT EXISTS, so running this file again changes nothing.

-- One dated flight. Identity = number + direction + scheduled time (never number + date).
-- seeded_at: set by the seed command on outbound (D) flights only, in the same
-- transaction that creates the bookings of that flight. NULL = not seeded.
CREATE TABLE IF NOT EXISTS flight (
    id             bigserial PRIMARY KEY,
    flight_number  text        NOT NULL,
    direction      text        NOT NULL CHECK (direction IN ('D', 'A')),  -- D = departs Ben Gurion
    airport_code   text        NOT NULL,
    scheduled_time timestamptz NOT NULL,
    seeded_at      timestamptz,
    UNIQUE (flight_number, direction, scheduled_time)
);

CREATE TABLE IF NOT EXISTS booking (
    id              bigserial PRIMARY KEY,
    traveler_name   text          NOT NULL,
    traveler_email  text          NOT NULL,
    passenger_count integer       NOT NULL CHECK (passenger_count BETWEEN 1 AND 9),
    package_price   numeric(10,2) NOT NULL CHECK (package_price > 0),
    status          text          NOT NULL DEFAULT 'ACTIVE'
);

-- Two segments per booking: the CHECK allows two legs, the UNIQUE allows each once.
CREATE TABLE IF NOT EXISTS segment (
    id         bigserial PRIMARY KEY,
    booking_id bigint NOT NULL REFERENCES booking (id),
    flight_id  bigint NOT NULL REFERENCES flight (id),
    leg        text   NOT NULL CHECK (leg IN ('outbound', 'return')),
    status     text   NOT NULL DEFAULT 'confirmed'
               CHECK (status IN ('confirmed', 'time_changed', 'cancelled')),
    UNIQUE (booking_id, leg)
);

-- One disruption per flight (FR3): the first one is final, later updates are ignored.
-- type is not checked here: M2 adds more types, and the code validates them.
-- job_sent_at: NULL until the job for this disruption is sent to the queue (step 3.5).
CREATE TABLE IF NOT EXISTS disruption (
    id          bigserial PRIMARY KEY,
    flight_id   bigint      NOT NULL REFERENCES flight (id),
    type        text        NOT NULL,
    source      text        NOT NULL,
    notice_at   timestamptz NOT NULL,
    job_sent_at timestamptz,
    UNIQUE (flight_id)
);

-- Step 9.3a: a new disruption type stores its time (the new departure time of a delay or an early departure).
ALTER TABLE disruption ADD COLUMN IF NOT EXISTS new_time timestamptz;

-- Step 10.2: the allocation plan of the job, saved by agent-service before its first hold. The first write wins.
ALTER TABLE disruption ADD COLUMN IF NOT EXISTS plan jsonb;

-- One case per booking per disruption. token is the one-case link, with its expiry.
CREATE TABLE IF NOT EXISTS case_ (
    id               bigserial PRIMARY KEY,
    booking_id       bigint NOT NULL REFERENCES booking (id),
    disruption_id    bigint NOT NULL REFERENCES disruption (id),
    status           text   NOT NULL DEFAULT 'OPEN'
                     CHECK (status IN ('OPEN', 'OFFERED', 'CHOSEN', 'DONE', 'CONTACT', 'INFORMED')),
    token            text   UNIQUE,
    token_expires_at timestamptz,
    chosen_offer_id  bigint,        -- the offer the traveler chose (step 5.2); the foreign key is added below
    chosen_at        timestamptz,
    UNIQUE (booking_id, disruption_id)
);

-- Step 10.1: when the case became OPEN, for the 10 minute rule. Cases made before this step get the time
-- of the migration, so they also get 10 minutes.
ALTER TABLE case_ ADD COLUMN IF NOT EXISTS opened_at timestamptz NOT NULL DEFAULT now();

-- Step 10.3: how many times the TIMER retried a CHOSEN case that did not finish (the traveler's clicks do not count).
ALTER TABLE case_ ADD COLUMN IF NOT EXISTS choice_attempts integer NOT NULL DEFAULT 0;

-- Step 7.6: the rights text of the case (written by agent-service). IF NOT EXISTS: safe on a database that
-- already has the table, and when this file runs again.
ALTER TABLE case_ ADD COLUMN IF NOT EXISTS explanation text;

-- Step 9.3a: the status INFORMED (a delay of 2h: rights message, no offers). The name is fixed, so this runs once.
-- An existing database still has the old check under its automatic name: it is replaced here.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'case_status_check'
                   AND connamespace = current_schema()::regnamespace) THEN
        ALTER TABLE case_ DROP CONSTRAINT IF EXISTS case__status_check;
        ALTER TABLE case_ ADD CONSTRAINT case_status_check
            CHECK (status IN ('OPEN', 'OFFERED', 'CHOSEN', 'DONE', 'CONTACT', 'INFORMED'));
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS offer (
    id                  bigserial PRIMARY KEY,
    case_id             bigint NOT NULL REFERENCES case_ (id),
    kind                text   NOT NULL CHECK (kind IN ('ALTERNATIVE', 'REFUND')),
    flight_id           bigint REFERENCES flight (id),  -- NULL for a refund
    hold_id             text,                           -- hold id in suppliers-sim
    refund_amount       numeric(10,2),
    compensation_amount numeric(10,2),
    expires_at          timestamptz
);

-- Step 9.6: the compensation of this alternative is half (law section 6(b)), so the traveler is told why.
ALTER TABLE offer ADD COLUMN IF NOT EXISTS half_compensation boolean NOT NULL DEFAULT false;

-- case_ is created before offer, so the foreign key is added after both exist.
-- The DO block makes the file safe to run again (ADD CONSTRAINT has no IF NOT EXISTS).
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'case_chosen_offer_fk'
                   AND connamespace = current_schema()::regnamespace) THEN
        ALTER TABLE case_ ADD CONSTRAINT case_chosen_offer_fk
            FOREIGN KEY (chosen_offer_id) REFERENCES offer (id);
    END IF;
END $$;

-- Append-only: the code only inserts here.
CREATE TABLE IF NOT EXISTS notification (
    id      bigserial PRIMARY KEY,
    case_id bigint      NOT NULL REFERENCES case_ (id),
    channel text        NOT NULL,
    body    text        NOT NULL,
    sent_at timestamptz NOT NULL DEFAULT now()
);

-- Step 14.2: what happened to the email of a notification (notification itself stays append-only). No row yet
-- means not handled. The notifications that exist when the table is FIRST created are marked SKIPPED, so turning
-- email on never sends old ones. The IF makes that happen once: later runs of this file change nothing.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_tables WHERE schemaname = current_schema() AND tablename = 'email_delivery') THEN
        CREATE TABLE email_delivery (
            notification_id bigint      PRIMARY KEY REFERENCES notification (id),
            status          text        NOT NULL
                            CHECK (status IN ('SKIPPED', 'SENDING', 'SENT', 'RETRY', 'FAILED')),
            attempts        integer     NOT NULL DEFAULT 0,
            updated_at      timestamptz NOT NULL DEFAULT now()
        );
        INSERT INTO email_delivery (notification_id, status) SELECT id, 'SKIPPED' FROM notification;
    END IF;
END $$;

-- Step 17.1: the hotel stay of a booking (invented data). A booking has 0 or 1 stay (0 = flight only).
-- Free cancellation lasts until free_cancel_until; a non-refundable stay has a date long past. After that
-- date, dropped nights cost one night (the first), however many they are.
CREATE TABLE IF NOT EXISTS hotel_stay (
    booking_id        bigint        PRIMARY KEY REFERENCES booking (id),
    check_in          date          NOT NULL,
    check_out         date          NOT NULL,
    nightly_price     numeric(10,2) NOT NULL CHECK (nightly_price > 0),
    price_paid        numeric(10,2) NOT NULL CHECK (price_paid > 0),
    free_cancel_until date          NOT NULL,
    CHECK (check_out > check_in)
);

-- Step 17.4: what this offer does to the hotel (written by agent-service). NULL: flight only, or an older offer.
ALTER TABLE offer ADD COLUMN IF NOT EXISTS hotel jsonb;

-- Step 17.5. A cancelled stay is kept, marked. seat_confirmed: a choice whose seat is already confirmed is
-- never undone. hotel_failed: the choice ended but the hotel was not changed (the page says to contact us).
ALTER TABLE hotel_stay ADD COLUMN IF NOT EXISTS cancelled boolean NOT NULL DEFAULT false;
ALTER TABLE case_ ADD COLUMN IF NOT EXISTS seat_confirmed boolean NOT NULL DEFAULT false;
ALTER TABLE case_ ADD COLUMN IF NOT EXISTS hotel_failed boolean NOT NULL DEFAULT false;
