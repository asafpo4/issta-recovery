"""PR 9.5: the keep-your-flight sentence of a 5h delay (email and offer page) and the neutral demo failure page.

Pure text checks plus the offer page of a delayed case. No network, no AWS, no model.
"""

from datetime import datetime, timezone

from app.messages import KEEP_FLIGHT, departed_delay_text
from app.pages import render_page
from app.demo import FAILED
from tests.test_delay_5h import api, book, offered, post, row, world  # noqa: F401  (pytest fixtures)


def test_the_keep_flight_sentence_is_the_agreed_text():
    assert KEEP_FLIGHT == (
        "You can also keep your flight: do nothing and you fly at the new time. In that case there is no refund."
    )


def test_the_departed_text_does_not_get_the_keep_flight_sentence():
    text = departed_delay_text("123", "D", "TLV", datetime(2026, 12, 8, 21, 0, tzinfo=timezone.utc))

    assert KEEP_FLIGHT not in text


def test_the_offer_page_of_a_5h_delay_gives_the_keep_flight_sentence(api, db, world):  # noqa: F811
    token, _ = offered(api, db, world)

    html = api.get(f"/offers/{token}").text

    assert KEEP_FLIGHT in html


def test_the_failed_demo_page_is_neutral():
    response = render_page(FAILED)
    html = response.body.decode()

    assert response.status_code == 502
    assert "Request failed" in html
    assert "Cancellation" not in html
