"""The fixed texts of the traveler pages (offers, choice, errors), in English and Hebrew, in ONE table.

The language comes from the link: ?lang=he gives Hebrew, anything else English. No cookie, no database.
English stays exactly what the pages said before Hebrew existed. Where a text is a constant in messages.py,
the English entry IS that constant, so the two cannot drift. messages.py (the emails) does not change.

review=True marks a Hebrew sentence that talks about law, money rights or compensation: a person must check it.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import NamedTuple

from markupsafe import Markup

from app.messages import DELAY_5H_RIGHTS, HALF_NOTE, HOTEL_CONTACT, KEEP_FLIGHT, OWN_FLIGHT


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
    # The time left of a hold: a second short text next to the exact "held until" one (see time_left).
    "left.under_minute": Text("less than a minute left", "נותר פחות מדקה"),
    "left.minute": Text("about 1 minute left", "נותרה כדקה אחת"),
    "left.minutes": Text("about {n} minutes left", "נותרו כ-{n} דקות"),
    "left.hours": Text("about {n} hours left", "נותרו כ-{n} שעות"),
    # On the first held alternative, when there are two or more. A Hebrew sentence a person must read once.
    "offers.recommended": Text("Suggested by our system", "מוצעת על ידי המערכת שלנו", review=True),
    "offers.hold_ended": Text("This hold ended: no longer held.", "השמירה הסתיימה: הטיסה כבר אינה שמורה."),
    "flight_line": Text("Flight {number}, {route}", "טיסה {number}, {route}"),
    "offers.arrives": Text("Arrives in Israel {time}", "נחיתה בישראל: {time}"),
    "offers.departs": Text("Departs {time} (Israel time)", "יציאה: {time} (שעון ישראל)"),
    "compensation_line": Text("Compensation: {value}", "פיצוי: {value}", review=True),
    "own_flight": Text(OWN_FLIGHT, "זו הטיסה שלך, בשעתה החדשה."),
    "offers.choose_flight": Text("Choose this flight", "בחירת הטיסה הזו"),
    "offers.no_alternative": Text(
        "We could not find an alternative for you. Please contact an Issta representative.",
        "לא מצאנו עבורך טיסה חלופית. נא ליצור קשר עם נציג של Issta.",
    ),
    "offers.refund": Text("Refund", "החזר כספי"),
    "offers.valid_until": Text("Valid until {time} (Israel time)", "בתוקף עד {time} (שעון ישראל)"),
    "refund_line": Text("Refund: {amount}", "החזר: {amount}", review=True),
    "refund_compensation": Text("Compensation with the refund: {value}", "פיצוי יחד עם ההחזר: {value}", review=True),
    "offers.choose_refund": Text("Choose the refund", "בחירת ההחזר"),
    # The confirm page (slice 2a): the summary before the choice. The money lines are the shared ones above.
    "confirm.title": Text("Review your choice", "בדיקת הבחירה"),
    "confirm.lead": Text("Please check the details before you confirm.", "נא לבדוק את הפרטים לפני האישור."),
    "confirm.alternative": Text("Your new flight", "הטיסה החדשה שלך"),
    "confirm.refund": Text("Your refund", "ההחזר שלך"),
    "confirm.button": Text("Confirm", "אישור"),
    "confirm.back": Text("Back", "חזרה"),
    # The choice page.
    "chosen.title": Text("Your choice", "הבחירה שלך"),
    "chosen.confirmed_title": Text("Your choice is confirmed", "הבחירה שלך אושרה"),
    "chosen.recorded_title": Text("We recorded your choice", "רשמנו את הבחירה שלך"),
    "chosen.not_finished": Text(
        "We have not finished it yet. We are still finishing it now.",
        "עדיין לא סיימנו. אנחנו מסיימים אותה עכשיו.",
    ),
    "chosen.calendar": Text("Add to calendar", "הוספה ליומן"),
    "chosen.print": Text(
        "To keep a copy, use your browser's Print and choose Save as PDF.",
        "כדי לשמור עותק, יש להשתמש באפשרות ההדפסה של הדפדפן ולבחור שמירה כ-PDF.",
    ),
    "chosen.seats": Text("Your seats are confirmed.", "המקומות שלך אושרו."),
    "chosen.refund_recorded": Text("Your refund is recorded.", "ההחזר הכספי שלך נרשם.", review=True),
    "chosen.booking_cancelled": Text("Your booking is cancelled.", "ההזמנה שלך בוטלה."),
    "chosen.retry": Text(
        "Press the button to try again. It is safe to press it more than once.",
        "נא ללחוץ שוב על הכפתור. אפשר ללחוץ יותר מפעם אחת בבטחה.",
    ),
    "chosen.finish": Text("Finish now", "סיום עכשיו"),
    # Shared with the emails: the English is the messages.py constant itself.
    "hotel_contact": Text(HOTEL_CONTACT, "לא הצלחנו לעדכן את הזמנת המלון שלך. נא ליצור קשר עם נציג של Issta לגבי המלון."),
    "keep_flight": Text(KEEP_FLIGHT, "אפשר גם להישאר על הטיסה: אין צורך לעשות דבר, והטיסה תתקיים בשעה החדשה. במקרה כזה אין החזר כספי.", review=True),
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
    # The rights block. Each English entry is a sentence of agent-service law.template_text (a test builds the
    # whole text and compares it), and each Hebrew entry translates the sentence next to it, citing the SAME
    # section. The letters of a section are the law's Hebrew letters: 6(a)(2) is סעיף 6(א)(2), 6(c) is 6(ג).
    # Every one needs a human check (review=True). It is information, not legal advice.
    "rights.heading": Text("Your rights under the law", "הזכויות שלך לפי החוק", review=True),
    "rights.title": Text("About your rights", "על הזכויות שלך", review=True),
    "rights.cancelled": Text("Your flight was cancelled by the airline.", "הטיסה שלך בוטלה על ידי חברת התעופה.", review=True),
    # Section 6(a)(2): the traveler chooses. {choice} is one of the four phrases below.
    "rights.choice": Text(
        "Under the Aviation Services Law (Compensation and Assistance), 2012, you may choose {choice} (section 6(a)(2)).",
        "לפי חוק שירותי תעופה (פיצוי וסיוע), התשע״ב-2012, אפשר לבחור {choice} (סעיף 6(א)(2)).",
        review=True,
    ),
    "rights.choice.ticket_alts": Text(
        "a refund of your ticket or a replacement flight", "החזר כספי עבור הכרטיס או טיסה חלופית", review=True
    ),
    "rights.choice.ticket": Text("a refund of your ticket", "החזר כספי עבור הכרטיס", review=True),
    "rights.choice.refund_alts": Text("a refund or a replacement flight", "החזר כספי או טיסה חלופית", review=True),
    "rights.choice.refund": Text("a refund", "החזר כספי", review=True),
    # Section 3(b)(2): the return flight of a round-trip ticket.
    "rights.return_half": Text(
        "Because the cancelled flight is the return flight of a round-trip ticket, the refund is half of the ticket price (section 3(b)(2)).",
        "מאחר שהטיסה שבוטלה היא טיסת החזור בכרטיס הלוך ושוב, ההחזר הוא מחצית ממחיר הכרטיס (סעיף 3(ב)(2)).",
        review=True,
    ),
    # Sections 6(a)(3) and 6(c): compensation owed.
    "rights.owed": Text(
        "You are also entitled to compensation wherever a sum is listed above (section 6(a)(3), Schedule 1).",
        "בנוסף, מגיע לך פיצוי בכל מקום שצוין לעיל סכום פיצוי (סעיף 6(א)(3), התוספת הראשונה).",
        review=True,
    ),
    "rights.owed_exempt_alts": Text(
        "No compensation is owed if you were told early enough, or if the replacement flight leaves and lands close enough to the original times (section 6(c)).",
        "לא מגיע פיצוי אם הודעו לך מספיק מוקדם, או אם הטיסה החלופית ממריאה ונוחתת קרוב מספיק לשעות המקוריות (סעיף 6(ג)).",
        review=True,
    ),
    "rights.owed_exempt": Text(
        "No compensation is owed if you were told early enough (section 6(c)).",
        "לא מגיע פיצוי אם הודעו לך מספיק מוקדם (סעיף 6(ג)).",
        review=True,
    ),
    # Section 6(c): no compensation here.
    "rights.none_alts": Text(
        "No compensation is owed here (section 6(c)): you were told early enough, or a replacement flight leaves and lands close enough to the original times.",
        "לא מגיע כאן פיצוי (סעיף 6(ג)): הודעו לך מספיק מוקדם, או שטיסה חלופית ממריאה ונוחתת קרוב מספיק לשעות המקוריות.",
        review=True,
    ),
    "rights.none": Text(
        "No compensation is owed here (section 6(c)): you were told early enough.",
        "לא מגיע כאן פיצוי (סעיף 6(ג)): הודעו לך מספיק מוקדם.",
        review=True,
    ),
    "rights.calculated": Text(
        "The amounts and flights in this message were calculated by Issta's system from your booking.",
        "הסכומים והטיסות בהודעה זו חושבו על ידי המערכת של Issta על סמך ההזמנה שלך.",
        review=True,
    ),
    # A delay of 5 hours or more (sections 7(a) and 7(b)): the English is messages.DELAY_5H_RIGHTS itself.
    "rights.delay_7a": Text(
        DELAY_5H_RIGHTS[0], "לפי סעיף 7(א) לחוק שירותי תעופה (2012) מגיעים לך מזון, משקאות ותקשורת.", review=True
    ),
    "rights.delay_7b": Text(
        DELAY_5H_RIGHTS[1], "לפי סעיף 7(ב), בעיכוב של 5 שעות או יותר אפשר לבחור החזר כספי או טיסה חלופית.", review=True
    ),
    "rights.delay_next_day": Text(
        DELAY_5H_RIGHTS[2], "אם הטיסה החלופית שנבחרה ממריאה למחרת, מגיעים לך גם לינה והסעה.", review=True
    ),
    # The demo page (slice 3): presenter only. Its English is the text the page always had (tests pin it).
    # The labels of demo.py are the constants there; each one has a key here, and a test checks they match.
    # The title of the demo page, for Issta's operations team (not a demo-only label), and the line under it.
    "demo.title": Text("Issta Operations: Flight Disruptions", "מוקד תפעול: שיבושי טיסות", review=True),
    "demo.subtitle": Text(
        "Demo: the buttons simulate a message from the airline.",
        "הדגמה: הכפתורים מדמים הודעה מחברת התעופה.",
        review=True,
    ),
    "demo.local_only": Text(" (local only)", " (מקומי בלבד)"),
    "demo.no_flights": Text("No flights.", "אין טיסות."),
    # The dashboard: the day headers, the rows, the tiles and the map.
    "demo.today": Text("TODAY", "היום", review=True),
    "demo.tomorrow": Text("TOMORROW", "מחר", review=True),
    "demo.count.one": Text("1 flight", "טיסה אחת", review=True),
    "demo.count.many": Text("{n} flights", "{n} טיסות", review=True),
    "demo.passengers.one": Text("1 passenger", "נוסע אחד", review=True),
    "demo.passengers.many": Text("{n} passengers", "{n} נוסעים", review=True),
    "demo.times_note": Text(
        "Times are Israel time. ↗ departure from Ben Gurion, ↘ arrival at Ben Gurion.",
        "השעות לפי שעון ישראל. ↗ יציאה מנתב״ג, ↘ נחיתה בנתב״ג.",
        review=True,
    ),
    "demo.tile.today": Text("flights today", "טיסות היום", review=True),
    "demo.tile.tomorrow": Text("flights tomorrow", "טיסות מחר", review=True),
    "demo.tile.waiting": Text("waiting for the traveler", "ממתינים לנוסע", review=True),
    "demo.tile.agent": Text("with an agent", "בטיפול נציג", review=True),
    "demo.map.label": Text("Routes from Ben Gurion", "מסלולים מנתב״ג", review=True),
    "demo.cancel": Text("Cancel", "ביטול"),
    "demo.leg.outbound": Text("Outbound flight", "טיסת הלוך"),
    "demo.leg.return": Text("Return flight", "טיסת חזור"),
    "demo.time.180": Text("Delay 3h", "עיכוב של 3 שעות"),
    "demo.time.360": Text("Delay 6h", "עיכוב של 6 שעות"),
    "demo.time.540": Text("Delay 9h", "עיכוב של 9 שעות"),
    "demo.time.-360": Text("Advance 6h", "הקדמה של 6 שעות"),
    "demo.left": Text("Flights that already left are not shown.", "טיסות שכבר יצאו אינן מוצגות."),
    "demo.timers_heading": Text("Timers", "טיימרים"),
    "demo.timer.0": Text("Run timers now", "הרצת הטיימרים עכשיו"),
    "demo.timer.11": Text("Run timers as 11 minutes later", "הרצת הטיימרים כאילו עברו 11 דקות"),
    "demo.timer.1500": Text("Run timers as 25 hours later", "הרצת הטיימרים כאילו עברו 25 שעות"),
    "demo.timers_note_local": Text(
        "They affect all local cases: every case that is due, and every choice that is waiting.",
        "ההשפעה על כל התיקים המקומיים: כל תיק שהגיע מועדו, וכל בחירה שממתינה.",
    ),
    "demo.timers_note": Text(
        "They affect all cases: every case that is due, and every choice that is waiting.",
        "ההשפעה על כל התיקים: כל תיק שהגיע מועדו, וכל בחירה שממתינה.",
    ),
    "demo.timers_supplier": Text(
        "The supplier ignores the moved clock here: seats stay held until their real expiry time.",
        "הספק מתעלם מהשעון שהוזז כאן: המקומות נשארים שמורים עד זמן התפוגה האמיתי שלהם.",
    ),
    "demo.cases_heading": Text("Cases", "תיקים"),
    "demo.col.case": Text("Case", "תיק"),
    "demo.col.flight": Text("Flight", "טיסה"),
    "demo.col.status": Text("Status", "סטטוס"),
    "demo.col.link": Text("Link", "קישור"),
    "demo.open_offer": Text("Open offer page", "פתיחת עמוד ההצעה"),
    "demo.no_cases": Text("No cases.", "אין תיקים."),
    # The message pages of the demo (login, refusals, failed request).
    # The footer of every page (slice A). Shown on the traveler pages too, so the demo is never mistaken for a real site.
    "footer": Text("Course project demo", "הדגמה של פרויקט קורס", review=True),
    # The search field of the demo page (slice B): one field for a flight number, an airport code or a city.
    "demo.search.label": Text("Search by flight number, airport code or city", "חיפוש לפי מספר טיסה, קוד שדה תעופה או עיר", review=True),
    "demo.search.button": Text("Search", "חיפוש", review=True),
    "demo.search.all": Text("Show all flights", "הצגת כל הטיסות", review=True),
    "demo.search.none": Text("No flight matches this search.", "אין טיסה שמתאימה לחיפוש.", review=True),
    "demo.not_here.title": Text("Page not found", "העמוד לא נמצא"),
    "demo.not_here.text": Text("There is nothing here.", "אין כאן דבר."),
    "demo.refused.title": Text("Refused", "הבקשה נדחתה"),
    "demo.refused.text": Text("This request came from another site.", "הבקשה הגיעה מאתר אחר."),
    "demo.login.title": Text("Password needed", "נדרשת סיסמה"),
    "demo.login.text": Text("This page needs the demo password.", "העמוד הזה דורש את סיסמת ההדגמה."),
    "demo.failed.title": Text("Request failed", "הבקשה נכשלה"),
    "demo.failed.text": Text(
        "The request was not sent. Check that the services are running.",
        "הבקשה לא נשלחה. נא לבדוק שהשירותים פועלים.",
    ),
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


# The day and month names of the dashboard's day headers, Monday and January first (no system locale is used).
WEEKDAYS = (
    ("Monday", "יום שני"), ("Tuesday", "יום שלישי"), ("Wednesday", "יום רביעי"), ("Thursday", "יום חמישי"),
    ("Friday", "יום שישי"), ("Saturday", "שבת"), ("Sunday", "יום ראשון"),
)
MONTHS = (
    ("January", "ינואר"), ("February", "פברואר"), ("March", "מרץ"), ("April", "אפריל"), ("May", "מאי"),
    ("June", "יוני"), ("July", "יולי"), ("August", "אוגוסט"), ("September", "ספטמבר"), ("October", "אוקטובר"),
    ("November", "נובמבר"), ("December", "דצמבר"),
)


def day_title(day: date, lang: str) -> str:
    """'Monday, 14 December' or 'יום שני, 14 בדצמבר'."""
    index = 1 if lang == "he" else 0
    weekday, month = WEEKDAYS[day.weekday()][index], MONTHS[day.month - 1][index]
    return f"{weekday}, {day.day} ב{month}" if lang == "he" else f"{weekday}, {day.day} {month}"


def flights_count(count: int, lang: str) -> str:
    return t("demo.count.one", lang) if count == 1 else t("demo.count.many", lang, n=count)


def passengers_count(count: int, lang: str) -> str:
    return t("demo.passengers.one", lang) if count == 1 else t("demo.passengers.many", lang, n=count)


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


def time_left(left: timedelta, lang: str) -> str:
    """How long a hold lasts, as one short text: minutes under 2 hours, then hours (rounded down).
    Under one minute: 'less than a minute'. The caller passes a positive time (a hold that ended shows no text)."""
    minutes = int(left.total_seconds() // 60)
    if minutes < 1:
        return t("left.under_minute", lang)
    if minutes == 1:
        return t("left.minute", lang)
    if minutes < 120:
        return t("left.minutes", lang, n=ltr(minutes, lang))
    return t("left.hours", lang, n=ltr(minutes // 60, lang))


class Situation(NamedTuple):
    """What decides the rights text of a case: the same three facts as agent-service law.Situation (8 combinations)."""

    leg: str  # "outbound" or "return"
    has_alternatives: bool
    compensation_owed: bool  # True when ANY offer (an alternative or the refund) has a compensation above 0


def rights_text(lang: str, situation: Situation | None = None, delayed: bool = False) -> str:
    """The fixed rights text of a case, in `lang`: the same sentences, in the same order, as agent-service
    law.template_text (English) or their Hebrew translation. A delay of 5h uses the fixed 7(a), 7(b) text instead.

    The page shows the Hebrew one in Hebrew mode, so the stored explanation (English, maybe model text) never shows.
    No amount, date or flight is in it: those are in the cards above it."""
    if delayed:
        parts = [t(key, lang) for key in ("rights.delay_7a", "rights.delay_7b", "rights.delay_next_day", "keep_flight")]
        text = "\n".join(parts)
    else:
        kind = "ticket" if situation.leg == "outbound" else "refund"  # the refund of a return flight is half (3(b)(2))
        choice = t("rights.choice." + kind + ("_alts" if situation.has_alternatives else ""), lang)
        parts = [t("rights.cancelled", lang), t("rights.choice", lang, choice=choice)]
        if situation.leg == "return":
            parts.append(t("rights.return_half", lang))
        if situation.compensation_owed:
            parts.append(t("rights.owed", lang))
            parts.append(t("rights.owed_exempt_alts" if situation.has_alternatives else "rights.owed_exempt", lang))
        else:
            parts.append(t("rights.none_alts" if situation.has_alternatives else "rights.none", lang))
        parts.append(t("rights.calculated", lang))
        text = t("rights.title", lang) + "\n" + " ".join(parts)
    # The parts are our own fixed sentences (Markup in Hebrew), so the joined Hebrew text is safe HTML as it is.
    return Markup(text) if lang == "he" else text
