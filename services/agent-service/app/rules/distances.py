"""Distance from Ben Gurion (TLV) to each destination airport, read from distances.csv.

Pure code: no network, no database. The CSV is committed. scripts/make_distances.py made it once.

How the law measures distance: Aviation Services Law 2012, section 12 ("חישוב מרחקים"):
    "המרחקים הנקובים בחוק זה יחושבו בהתאם למרחק הקצר ביותר בין שתי נקודות על פני משטח כדורי."
That is the great-circle distance over a sphere. The law does not name the two points and does not give a
radius. (Source of the quote: a Wikisource transcription, not the official Knesset text.)
The CSV uses the airport reference points of OurAirports and R = 6371.0088 km (project decisions), and the
distance is rounded UP to a whole km. The tier limits are whole numbers and inclusive ("up to 2,000 km"), so
d <= 2000 exactly when ceil(d) <= 2000: the ceiling never gives a wrong tier.

An airport that is not in the table raises UnknownAirport. Step 4.8 moves that case to CONTACT, with no
automatic offer. The lookup is exact-case and does no normalization.
"""

import csv
import re
from decimal import Decimal
from pathlib import Path

DISTANCES_CSV = Path(__file__).with_name("distances.csv")
COLUMNS = ("airport_code", "distance_km")
CODE = re.compile(r"[A-Z]{3}")  # the feed's airport codes are upper case (fixture)
WHOLE_KM = re.compile(r"[0-9]+")  # whole km only, no sign, no decimal point


class UnknownAirport(LookupError):
    """The airport code is not in the table."""


class DistancesFileError(ValueError):
    """distances.csv is not valid. The message has the line number, never the file contents."""


class DistanceTable:
    def __init__(self, km_by_code: dict[str, Decimal]) -> None:
        self._km = dict(km_by_code)

    def km(self, airport_code: str) -> Decimal:
        """The distance in whole km as a Decimal, ready for distance_tier. Exact-case match only."""
        if not isinstance(airport_code, str):
            raise TypeError("the airport code must be a string")
        try:
            return self._km[airport_code]
        except KeyError:
            raise UnknownAirport(f"no distance for airport code {airport_code!r}") from None

    def codes(self) -> frozenset[str]:
        return frozenset(self._km)


def load_distances(path: Path = DISTANCES_CSV) -> DistanceTable:
    km_by_code: dict[str, Decimal] = {}
    with open(path, newline="") as handle:
        reader = csv.DictReader(handle)
        if tuple(reader.fieldnames or ()) != COLUMNS:
            raise DistancesFileError(f"the columns must be: {', '.join(COLUMNS)}")
        for record in reader:
            line = reader.line_num
            if None in record:  # more fields than columns
                raise DistancesFileError(f"line {line}: too many fields")
            code, text = record["airport_code"], record["distance_km"]
            if code is None or not CODE.fullmatch(code):
                raise DistancesFileError(f"line {line}: the airport code must be 3 capital letters")
            if code in km_by_code:
                raise DistancesFileError(f"line {line}: airport code {code} appears twice")
            if text is None or not WHOLE_KM.fullmatch(text):
                raise DistancesFileError(f"line {line}: the distance must be a whole number of km")
            km = Decimal(text)  # text straight into Decimal, never through a float
            if km < 1:
                raise DistancesFileError(f"line {line}: the distance must be at least 1 km")
            km_by_code[code] = km
    return DistanceTable(km_by_code)
