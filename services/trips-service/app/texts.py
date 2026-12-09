"""The fixed texts of the traveler pages (offers, choice, errors), in English and Hebrew, in ONE table.

The language comes from the link: ?lang=he gives Hebrew, anything else English. No cookie, no database.
English stays exactly what the pages said before Hebrew existed. Where a text is a constant in messages.py,
the English entry IS that constant, so the two cannot drift. messages.py (the emails) does not change.

review=True marks a Hebrew sentence that talks about law, money rights or compensation: a person must check it.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import NamedTuple

from markupsafe import Markup

from app.messages import HALF_NOTE, HOTEL_CONTACT, KEEP_FLIGHT, OWN_FLIGHT


class Text(NamedTuple):
    en: str
    he: str
    review: bool = False


TEXTS: dict[str, Text] = {
    # The link that switches the language. On an English page it shows the Hebrew name, and the reverse.
    "switch": Text("עברית", "English"),
    "steps.aria": Text("Progress", "התקדמות"),
    "step.offer": Text("Offer", "הצעה"),
    "step.review": Text("Review", "בדיקה"),
    "step.confirmed": Text("Confirmed", "אישור"),
    "back.demo_page": Text("Back to the demo page", "חזרה לעמוד ההדגמה"),
    "back.demo": Text("Back to the demo", "חזרה להדגמה"),
    # The offers page.
    "offers.title": Text("Your offers", "ההצעות שלך"),
    "offers.delayed_title": Text("Your flight is delayed", "הטיסה שלך מתעכבת"),
    "offers.new_time": Text("New time: {time} (Israel time)", "השעה החדשה: {time} (שעון ישראל)"),
    "offers.late_title": Text("Your flight is delayed by {late_by}", "הטיסה שלך מתעכבת ב-{late_by}"),
    "late_cancel": Text(
        "By law a delay of 8 hours or more counts as a cancellation. You can choose to fly on it.",
        "לפי החוק, עיכוב של 8 שעות או יותר נחשב לביטול. אפשר לבחור לטוס בה.",
        review=True,
    ),
    "offers.cancelled_title": Text("Your flight was cancelled", "הטיסה שלך בוטלה"),
    "offers.holding": Text("We are holding these alternatives for you.", "אנחנו שומרים עבורך את החלופות האלה."),
    "offers.option": Text("Option {n}", "אפשרות {n}"),
    "offers.held_until": Text("Held until {time} (Israel time)", "שמורה עד {time} (שעון ישראל)"),
    "offers.hold_ended": Text("This hold ended: no longer held.", "השמירה הסתיימה: הטיסה כבר אינה שמורה."),
    "flight_line": Text("Flight {number}, {route}", "טיסה {number}, {route}"),
    "offers.arrives": Text("Arrives in Israel {time}", "נחיתה בישראל: {time}"),
    "offers.departs": Text("Departs {time} (Israel time)", "יציאה: {time} (שעון ישראל)"),
    "compensation_line": Text("Compensation: {value}", "פיצוי: {value}", review=True),
    "own_flight": Text(OWN_FLIGHT, "זו הטיסה שלך, בשעתה החדשה."),
    "offers.choose_flight": Text("Choose this flight", "לבחירה בטיסה זו"),
    "offers.no_alternative": Text(
        "We could not find an alternative for you. Please contact an Issta representative.",
        "לא מצאנו עבורך טיסה חלופית. נא ליצור קשר עם נציג של Issta.",
    ),
    "offers.refund": Text("Refund", "החזר כספי"),
    "offers.valid_until": Text("Valid until {time} (Israel time)", "בתוקף עד {time} (שעון ישראל)"),
    "refund_line": Text("Refund: {amount}", "החזר: {amount}", review=True),
    "refund_compensation": Text("Compensation with the refund: {value}", "פיצוי יחד עם ההחזר: {value}", review=True),
    "offers.choose_refund": Text("Choose the refund", "לבחירת ההחזר"),
    # The choice page.
    "chosen.title": Text("Your choice", "הבחירה שלך"),
    "chosen.confirmed_title": Text("Your choice is confirmed", "הבחירה שלך אושרה"),
    "chosen.recorded_title": Text("We recorded your choice", "רשמנו את הבחירה שלך"),
    "chosen.not_finished": Text(
        "We have not finished it yet. We are still finishing it now.",
        "עדיין לא סיימנו. אנחנו מסיימים אותה עכשיו.",
    ),
    "chosen.seats": Text("Your seats are confirmed.", "המקומות שלך אושרו."),
    "chosen.refund_recorded": Text("Your refund is recorded.", "ההחזר הכספי שלך נרשם.", review=True),
    "chosen.booking_cancelled": Text("Your booking is cancelled.", "ההזמנה שלך בוטלה."),
    "chosen.retry": Text(
        "Press the button to try again. It is safe to press it more than once.",
        "נא ללחוץ שוב על הכפתור. אפשר ללחוץ יותר מפעם אחת בבטחה.",
    ),
    "chosen.finish": Text("Finish now", "לסיום עכשיו"),
    # Shared with the emails: the English is the messages.py constant itself.
    "hotel_contact": Text(HOTEL_CONTACT, "לא הצלחנו לעדכן את הזמנת המלון שלך. נא ליצור קשר עם נציג של Issta לגבי המלון."),
    "keep_flight": Text(KEEP_FLIGHT, "אפשר גם להישאר על הטיסה: לא לעשות דבר, ותטוס בשעה החדשה. במקרה כזה אין החזר כספי.", review=True),
    "half_note": Text(HALF_NOTE, " (מחצית, לפי סעיף 6(ב))", review=True),
    "none_owed": Text("none owed", "לא מגיע פיצוי", review=True),
    # The hotel sentences. The English is the messages.hotel_line text (checked by the tests).
    "hotel.cancelled": Text("Hotel: cancelled. You get back {returned}.", "מלון: בוטל. יוחזרו לך {returned}.", review=True),
    "hotel.late": Text("Hotel: we will tell the hotel that you arrive late.", "מלון: נודיע למלון על הגעה מאוחרת."),
    "hotel.late_lost": Text(
        "Hotel: we will tell the hotel that you arrive late. You get back {returned} for {nights} you will not use.",
        "מלון: נודיע למלון על הגעה מאוחרת. יוחזרו לך {returned} עבור {nights} שלא ייעשה בהם שימוש.",
        review=True,
    ),
    "hotel.extra_one": Text(
        "Hotel: 1 extra night is added, at no cost to you.",
        "מלון: יתווסף לילה נוסף, ללא עלות עבורך.",
        review=True,
    ),
    "hotel.extra_many": Text(
        "Hotel: {n} extra nights are added, at no cost to you.",
        "מלון: יתווספו {n} לילות נוספים, ללא עלות עבורך.",
        review=True,
    ),
    "hotel.lost": Text(
        "Hotel: your stay ends {nights} earlier. You get back {returned}.",
        "מלון: השהייה תסתיים {nights} מוקדם יותר. יוחזרו לך {returned}.",
        review=True,
    ),
    "hotel.none": Text("Hotel: no change.", "מלון: ללא שינוי."),
    "nights.one": Text("1 night", "לילה אחד"),
    "nights.many": Text("{n} nights", "{n} לילות"),
    # The route of a flight. The airport code is wrapped in <bdi> in Hebrew (see ltr).
    "route.depart": Text("Ben Gurion to {code}", "מנתב״ג ל-{code}"),
    "route.arrive": Text("{code} to Ben Gurion", "מ-{code} לנתב״ג"),
    # A delay: hours and minutes. The Hebrew values are the words (שעה, דקה) built in duration().
    "duration.hm": Text("{h}h {m}m", "{h} ו-{m}"),
    "duration.h": Text("{h}h", "{h}"),
    # The error pages (pages.py): the title and the text of each message page.
    "error.not_found.title": Text("Page not found", "העמוד לא נמצא"),
    "error.not_found.text": Text("This link does not lead to an offer.", "הקישור הזה לא מוביל להצעה."),
    "error.expired.title": Text("Offer expired", "ההצעה פגה"),
    "error.expired.text": Text("This offer has expired.", "ההצעה הזו פגה."),
    "error.unavailable.title": Text("Offer unavailable", "ההצעה אינה זמינה"),
    "error.unavailable.text": Text("This offer is no longer available.", "ההצעה הזו אינה זמינה עוד."),
    "error.already.title": Text("Choice already made", "כבר נבחרה אפשרות"),
    "error.already.text": Text("You already chose another option.", "כבר בחרת אפשרות אחרת."),
    "error.hold_ended.title": Text("Hold ended", "השמירה הסתיימה"),
    "error.hold_ended.text": Text("This hold ended. Please choose another option.", "השמירה הסתיימה. נא לבחור אפשרות אחרת."),
}


def lang_of(value: str | None) -> str:
    """The language of a request: 'he' only for exactly 'he'. Anything else is English."""
    return "he" if value == "he" else "en"


def t(key: str, lang: str = "en", **values) -> str:
    """The text of `key` in `lang`, with the {placeholders} filled in.

    Hebrew comes back as Markup, so a value that is already Markup (see ltr) is kept as HTML, and any other value
    is escaped. English is a plain string: the template escapes it, as it always did.
    """
    entry = TEXTS[key]
    if lang == "he":
        return Markup(entry.he).format(**values)
    return entry.en.format(**values)


def ltr(value, lang: str):
    """A flight number, a time, an airport code or an amount, kept left to right inside Hebrew text.
    English gets the value unchanged, so the English page is the same as before."""
    if lang != "he":
        return value
    return Markup("<bdi>{}</bdi>").format(value)


def page_url(path: str, lang: str) -> str:
    """The path of a link on a traveler page: with ?lang=he in Hebrew, unchanged in English."""
    return f"{path}?lang=he" if lang == "he" else path


def money(amount: Decimal, lang: str):
    """An amount that is always a number, e.g. a refund: '3,060.00 NIS' or '3,060.00 ₪'."""
    if lang == "he":
        return ltr(f"{amount:,.2f} ₪", lang)
    return f"{amount:,.2f} NIS"


def money_or_none(amount: Decimal, lang: str):
    """A compensation: zero is 'none owed', not '0.00 NIS'."""
    return t("none_owed", lang) if amount == 0 else money(amount, lang)


def compensation(amount: Decimal, half: bool, lang: str):
    """A compensation, with the note for a half compensation (section 6(b))."""
    return money_or_none(amount, lang) + (t("half_note", lang) if half else "")


def route(direction: str, airport_code: str, lang: str) -> str:
    """'D' = departs Ben Gurion, 'A' = arrives at Ben Gurion."""
    key = "route.depart" if direction == "D" else "route.arrive"
    return t(key, lang, code=ltr(airport_code, lang))


def nights(count: int, lang: str) -> str:
    return t("nights.one", lang) if count == 1 else t("nights.many", lang, n=count)


def hotel_text(hotel: dict | None, lang: str) -> str:
    """One sentence about the hotel of one offer, or '' (a flight only, or an offer made before hotels).
    hotel is the stored JSON. Its 'cost' is Issta's and is never shown."""
    if hotel is None:
        return ""
    returned = money(Decimal(hotel["returned"]), lang)
    if hotel["cancelled"]:
        return t("hotel.cancelled", lang, returned=returned)
    lost, extra = hotel["nights_lost"], hotel["extra_nights"]
    if hotel["late_arrival"]:
        if lost:
            return t("hotel.late_lost", lang, returned=returned, nights=nights(lost, lang))
        return t("hotel.late", lang)
    if extra:
        return t("hotel.extra_one", lang) if extra == 1 else t("hotel.extra_many", lang, n=extra)
    if lost:
        return t("hotel.lost", lang, returned=returned, nights=nights(lost, lang))
    return t("hotel.none", lang)


def duration(delay: timedelta, lang: str) -> str:
    """A delay as hours and minutes: '9h 30m', or '2h' when there are no minutes."""
    hours, minutes = divmod(int(delay.total_seconds() // 60), 60)
    if lang == "he":
        # Hebrew uses the word for one ('שעה', 'דקה'); the number and the word for more.
        h = "שעה" if hours == 1 else f"{hours} שעות"
        m = "דקה" if minutes == 1 else f"{minutes} דקות"
    else:
        h, m = str(hours), str(minutes)
    return t("duration.hm", lang, h=h, m=m) if minutes else t("duration.h", lang, h=h)
