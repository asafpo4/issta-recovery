"""The route map of the demo page: the airport tables and the pure geometry of the inline SVG.

No database and no settings. Ben Gurion is in the middle. Each destination is in its real direction, and its distance
is drawn as the square root of the kilometres, so New York and Zanzibar fit without squeezing Europe into a dot.
"""

import math

from app import texts

# The English and the Hebrew name of each airport code the flights use (the 24 codes of the weekly table, WAW included).
# Used by the search field, the flight rows and the map: a code without a name shows as the code.
CITY_NAMES: dict[str, tuple[str, str]] = {
    "ATH": ("Athens", "אתונה"),
    "BER": ("Berlin", "ברלין"),
    "BGY": ("Milan Bergamo", "מילאנו ברגמו"),
    "BRI": ("Bari", "בארי"),
    "BUD": ("Budapest", "בודפשט"),
    "BUS": ("Batumi", "בטומי"),
    "FCO": ("Rome", "רומא"),
    "GNB": ("Grenoble", "גרנובל"),
    "GYD": ("Baku", "באקו"),
    "JFK": ("New York", "ניו יורק"),
    "LCA": ("Larnaca", "לרנקה"),
    "LTN": ("London Luton", "לונדון לוטון"),
    "MAD": ("Madrid", "מדריד"),
    "MUC": ("Munich", "מינכן"),
    "MXP": ("Milan Malpensa", "מילאנו מלפנסה"),
    "OTP": ("Bucharest", "בוקרשט"),
    "PFO": ("Paphos", "פפוס"),
    "PRG": ("Prague", "פראג"),
    "SOF": ("Sofia", "סופיה"),
    "TBS": ("Tbilisi", "טביליסי"),
    "VIT": ("Vitoria", "ויטוריה"),
    "VRN": ("Verona", "ורונה"),
    "WAW": ("Warsaw", "ורשה"),
    "ZNZ": ("Zanzibar", "זנזיבר"),
}

# (latitude, longitude) in degrees of the same codes, rounded to two decimals. Typed by hand; a test compares the
# distances they give with the distance table of agent-service.
AIRPORT_COORDS: dict[str, tuple[float, float]] = {
    "ATH": (37.94, 23.95),
    "BER": (52.36, 13.50),
    "BGY": (45.67, 9.70),
    "BRI": (41.14, 16.76),
    "BUD": (47.44, 19.26),
    "BUS": (41.61, 41.60),
    "FCO": (41.80, 12.25),
    "GNB": (45.36, 5.33),
    "GYD": (40.47, 50.05),
    "JFK": (40.64, -73.78),
    "LCA": (34.88, 33.63),
    "LTN": (51.87, -0.37),
    "MAD": (40.47, -3.56),
    "MUC": (48.35, 11.79),
    "MXP": (45.63, 8.72),
    "OTP": (44.57, 26.09),
    "PFO": (34.72, 32.49),
    "PRG": (50.10, 14.26),
    "SOF": (42.70, 23.41),
    "TBS": (41.67, 44.95),
    "VIT": (42.88, -2.72),
    "VRN": (45.40, 10.89),
    "WAW": (52.17, 20.97),
    "ZNZ": (-6.22, 39.22),
}

BEN_GURION = (32.01, 34.89)
EARTH_RADIUS_KM = 6371
CENTRE = (660, 300)  # Ben Gurion in the picture
SCALE = 4.5  # picture units for one square root of a kilometre
VIEW_BOX = (160, -20, 1000, 630)  # left, top, width, height
RINGS_KM = (500, 2000, 4500, 9000)
LABEL_WIDTH = 70  # picture units: the widest label, "XXX · 99"
LEADER_FROM = 25  # a label farther than this from its dot gets a thin line to it

# Where each label is written: (x, y of the text line, anchor). Set by hand, because many European airports are a few
# units apart: seven of them are listed in one column on the left. A test checks that no label touches another one.
LABEL_POSITIONS: dict[str, tuple[int, int, str]] = {
    # the column of the close western airports, top to bottom
    "LTN": (395, 30, "end"),
    "PRG": (395, 49, "end"),
    "MUC": (395, 68, "end"),
    "BGY": (395, 87, "end"),
    "VRN": (395, 106, "end"),
    "MXP": (395, 125, "end"),
    "GNB": (395, 144, "end"),
    # next to their dots
    "JFK": (338, 9, "end"),
    "VIT": (422, 166, "end"),
    "MAD": (402, 186, "end"),
    "FCO": (474, 200, "end"),
    "BRI": (500, 220, "end"),
    "BER": (546, 74, "start"),
    "WAW": (583, 97, "start"),
    "BUD": (556, 125, "start"),
    "OTP": (591, 144, "start"),
    "SOF": (563, 165, "start"),
    "ATH": (545, 212, "start"),
    "PFO": (600, 245, "end"),
    "LCA": (642, 220, "start"),
    "BUS": (736, 148, "end"),
    "TBS": (771, 172, "start"),
    "GYD": (812, 190, "start"),
    "ZNZ": (706, 597, "start"),
}


def city_name(code: str, lang: str = "en") -> str:
    """The city of an airport code in the page's language, or the code itself."""
    if code not in CITY_NAMES:
        return code
    english, hebrew = CITY_NAMES[code]
    return hebrew if lang == "he" else english


def distance_and_bearing(latitude: float, longitude: float) -> tuple[float, float]:
    """From Ben Gurion: the great-circle distance in km, and the direction in radians clockwise from north."""
    lat1, lon1 = map(math.radians, BEN_GURION)
    lat2, lon2 = map(math.radians, (latitude, longitude))
    east = lon2 - lon1
    cosine = math.sin(lat1) * math.sin(lat2) + math.cos(lat1) * math.cos(lat2) * math.cos(east)
    distance = EARTH_RADIUS_KM * math.acos(max(-1.0, min(1.0, cosine)))
    bearing = math.atan2(
        math.sin(east) * math.cos(lat2),
        math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(east),
    )
    return distance, bearing


def project(latitude: float, longitude: float) -> tuple[int, int]:
    """The place of an airport in the picture. North is up and east is right, in both languages."""
    distance, bearing = distance_and_bearing(latitude, longitude)
    radius = SCALE * math.sqrt(distance)
    return round(CENTRE[0] + radius * math.sin(bearing)), round(CENTRE[1] - radius * math.cos(bearing))


def _destination(code: str, count: int, lang: str) -> dict:
    x, y = project(*AIRPORT_COORDS[code])
    label_x, label_y, anchor = LABEL_POSITIONS[code]
    centre_x, centre_y = CENTRE
    # The route is a curve: its control point is the middle of the straight line, lifted by a fifth of its length.
    bend_x, bend_y = (centre_x + x) // 2, round((centre_y + y) / 2 - 0.2 * math.dist(CENTRE, (x, y)))
    line_end = (label_x + 4 if anchor == "end" else label_x - 4, label_y - 5)
    city = city_name(code, lang)
    busy = count > 0
    return {
        "code": code,
        "href": f"/demo?q={code}&lang=he" if lang == "he" else f"/demo?q={code}",
        "name": f"{city}: {texts.flights_count(count, lang)}" if busy else city,  # the tooltip
        "x": x,
        "y": y,
        "path": f"M{centre_x},{centre_y} Q{bend_x},{bend_y} {x},{y}",
        "busy": busy,
        "width": round(1 + 0.9 * min(count, 5), 1),
        "radius": 5 + min(count, 3) if busy else 4,  # a destination with no flight today is a small dot
        # Only a destination with flights today has a label and a leader line. The others have a dot and a tooltip.
        "text": f"{code} · {count}" if busy else None,
        "label_x": label_x,
        "label_y": label_y,
        "anchor": anchor,
        "leader": line_end if busy and math.dist((x, y), line_end) > LEADER_FROM else None,
    }


def build_map(today_counts: dict[str, int], lang: str = "en") -> dict:
    """What the SVG template draws. today_counts: airport code -> flights today (a code we do not know is ignored)."""
    destinations = [_destination(code, today_counts.get(code, 0), lang) for code in CITY_NAMES]
    rings = []
    for km in RINGS_KM:
        radius = round(SCALE * math.sqrt(km))
        offset = round(radius * 0.71)  # the ring's distance is written at its lower right
        rings.append({"radius": radius, "text": f"{km:,} km", "x": CENTRE[0] + offset + 4, "y": CENTRE[1] + offset})
    return {
        "view_box": VIEW_BOX,
        "centre": CENTRE,
        "rings": rings,
        # The grey ones first, so the green routes are drawn on top of them.
        "destinations": sorted(destinations, key=lambda d: d["busy"]),
    }
