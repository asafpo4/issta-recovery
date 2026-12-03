"""One-off script: makes app/rules/distances.csv. Run it once from the agent-service folder:

    uv run python -m scripts.make_distances

No network: the airport coordinates are inside this file, as text.

SOURCE OF THE COORDINATES: OurAirports airports.csv (latitude_deg, longitude_deg of each airport),
downloaded on 2026-12-02, SHA-256 8668bf306136f876632932c2d111bfdad26d4f386b201a75eeafef2f9c684e67.
License line not yet confirmed (the user is checking https://ourairports.com/data/).
The points are the airport reference points of that source. TLV (Ben Gurion) is the origin of every flight.
The user checked the table against OpenFlights. BER is not in OpenFlights (no second source for it).

HOW THE LAW MEASURES DISTANCE: Aviation Services Law 2012, section 12 ("חישוב מרחקים"):
    "המרחקים הנקובים בחוק זה יחושבו בהתאם למרחק הקצר ביותר בין שתי נקודות על פני משטח כדורי."
That is the great-circle distance over a sphere. The law does not name the two points and does not give a
radius. (Source of the quote: a Wikisource transcription, not the official Knesset text.)

METHOD: haversine, a = sin^2(dlat/2) + cos(lat1) cos(lat2) sin^2(dlon/2), d = 2 R asin(sqrt(a)),
R = 6371.0088 km (IUGG mean radius). The trigonometry uses float (math); that is accepted here, in this
one-off script only. The result is rounded UP (ceiling) to a whole km and written as text. The tier limits
are whole numbers and inclusive ("up to 2,000 km"), so d <= 2000 exactly when ceil(d) <= 2000: the ceiling
never gives a wrong tier, rounding half up can.
"""

import csv
import math
import sys
from decimal import Decimal
from pathlib import Path

from app.rules.tiers import TIER_LIMITS_KM, distance_tier

EARTH_RADIUS_KM = Decimal("6371.0088")  # IUGG mean radius: (2a + b) / 3 with the WGS-84 a and b
ORIGIN = "TLV"
OUTPUT = Path(__file__).resolve().parents[1] / "app" / "rules" / "distances.csv"
STOP_NEAR_LIMIT_KM = Decimal("25")  # the user's rule: stop and show if a destination is this close to a limit
DANGER_KM = Decimal("150")  # listed for the user's independent check
UNSTABLE_KM = 0.001  # an exact value this close to a whole number could round the other way with float noise

# airport code: (latitude, longitude) in degrees, exactly as in the source
COORDS = {
    "TLV": ("32.011398", "34.8867"),  # source id 4411: Ben Gurion International Airport
    "ATH": ("37.936401", "23.9445"),  # source id 4251: Athens Eleftherios Venizelos International Airport
    "BER": ("52.361738", "13.502341"),  # source id 301881: Berlin Brandenburg Airport
    "BGY": ("45.669362", "9.708851"),  # source id 4341: Il Caravaggio International Airport
    "BRI": ("41.138901", "16.760599"),  # source id 4310: Bari Karol Wojtyła International Airport
    "BUD": ("47.43018", "19.262393"),  # source id 4296: Budapest Liszt Ferenc International Airport
    "BUS": ("41.60939", "41.600315"),  # source id 6452: Alexander Kartveli Batumi International Airport
    "FCO": ("41.804532", "12.251998"),  # source id 4372: Rome–Fiumicino Leonardo da Vinci International Airport
    "GNB": ("45.3629", "5.32937"),  # source id 4142: Grenoble Alpes Isère Airport
    "GYD": ("40.47278", "50.050931"),  # source id 6440: Heydar Aliyev International Airport
    "JFK": ("40.639447", "-73.779317"),  # source id 3622: John F. Kennedy International Airport
    "LCA": ("34.875099", "33.624901"),  # source id 3980: Larnaca International Airport
    "LTN": ("51.874699", "-0.368333"),  # source id 2419: London Luton Airport
    "MAD": ("40.493407", "-3.572249"),  # source id 4019: Adolfo Suárez Madrid–Barajas Airport
    "MUC": ("48.353802", "11.7861"),  # source id 2218: Munich Airport
    "MXP": ("45.6306", "8.72811"),  # source id 4340: Milan Malpensa International Airport
    "PFO": ("34.717999", "32.485699"),  # source id 3981: Paphos International Airport
    "PRG": ("50.100874", "14.259911"),  # source id 4408: Václav Havel Airport Prague
    "SOF": ("42.696357", "23.417671"),  # source id 3977: Sofia Airport
    "TBS": ("41.669201", "44.9547"),  # source id 6453: Tbilisi International Airport
    "VIT": ("42.882801", "-2.72447"),  # source id 4045: Vitoria Airport
    "VRN": ("45.394955", "10.887303"),  # source id 4366: Verona Villafranca Valerio Catullo Airport
    "WAW": ("52.165699", "20.9671"),  # source id 2637: Warsaw Chopin Airport
    "ZNZ": ("-6.22202", "39.224899"),  # source id 3260: Abeid Amani Karume International Airport
}


def exact_distance_km(lat1: Decimal, lon1: Decimal, lat2: Decimal, lon2: Decimal) -> float:
    """The great-circle distance in km by haversine. Inputs are degrees as Decimal."""
    phi1, phi2 = math.radians(float(lat1)), math.radians(float(lat2))
    d_phi = phi2 - phi1
    d_lambda = math.radians(float(lon2) - float(lon1))
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * float(EARTH_RADIUS_KM) * math.asin(math.sqrt(a))


def round_up_km(exact: float) -> int:
    """Whole km, rounded UP."""
    return math.ceil(exact)


def main() -> int:
    origin = tuple(Decimal(text) for text in COORDS[ORIGIN])
    rows = []
    for code in sorted(c for c in COORDS if c != ORIGIN):
        exact = exact_distance_km(*origin, *(Decimal(text) for text in COORDS[code]))
        rows.append((code, exact, round_up_km(exact)))

    print(f"{'code':5}{'exact km':>12}{'rounded up':>12}{'tier':>6}")
    for code, exact, rounded in rows:
        print(f"{code:5}{exact:12.3f}{rounded:12d}{distance_tier(Decimal(rounded)):6d}")

    def gap(exact: float) -> Decimal:
        return min(abs(Decimal(str(exact)) - limit) for limit in TIER_LIMITS_KM)

    close = sorted((gap(exact), code, exact, rounded) for code, exact, rounded in rows if gap(exact) <= DANGER_KM)
    print(f"\nWithin {DANGER_KM} km of 2,000 or 4,500 km (the dangerous ones):")
    for g, code, exact, rounded in close:
        print(f"  {code}: exact {exact:.3f}, rounded {rounded}, tier {distance_tier(Decimal(rounded))}, {g:.3f} km from a limit")
    unstable = [code for code, exact, _ in rows if abs(exact - round(exact)) < UNSTABLE_KM]
    print("Exact value within 0.001 km of a whole number:", unstable or "none")

    if any(g <= STOP_NEAR_LIMIT_KM for g, *_ in close):
        print(f"\nSTOP: a destination is within {STOP_NEAR_LIMIT_KM} km of a limit. The CSV was NOT written.")
        return 2

    with open(OUTPUT, "w", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(["airport_code", "distance_km"])
        writer.writerows((code, rounded) for code, _, rounded in rows)
    print(f"\nWrote {len(rows)} rows to {OUTPUT.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
