"""Small helpers shared by the seat and hold tests."""

FLIGHT_TIME = "2026-12-08T08:30:00Z"

# Fake webhook settings for the tests. The key is not a real secret.
TRIPS_WEBHOOK_URL = "http://127.0.0.1:8000/webhooks/airline"
WEBHOOK_KEY = "test-key-0123456789abcdef"


def block(number="6H123", when=FLIGHT_TIME, total=20, sold=7, **extra):
    data = {
        "flight_number": number,
        "direction": "D",
        "airport_code": "ATH",
        "scheduled_time": when,
        "total": total,
        "sold": sold,
    }
    return {**data, **extra}


def get_block(client, number="6H123", direction="D", when=FLIGHT_TIME):
    return client.get("/seat-blocks", params={"flight_number": number, "direction": direction, "scheduled_time": when})


def hold_body(passengers, case_id="case-1", number="6H123", when=FLIGHT_TIME, **extra):
    data = {
        "case_id": case_id,
        "flight_number": number,
        "direction": "D",
        "scheduled_time": when,
        "passengers": passengers,
        "expires_at": "2026-12-09T08:30:00Z",
    }
    return {**data, **extra}


def hold_seats(client, passengers, case_id="case-1", number="6H123", when=FLIGHT_TIME):
    return client.post("/seat-holds", json=hold_body(passengers, case_id, number, when))
