from decimal import ROUND_CEILING, Decimal

import pytest

from app.rules.distances import DistancesFileError, DistanceTable, UnknownAirport, load_distances
from app.rules.tiers import distance_tier

# The destination codes in services/trips-service/fixtures/flights.json (TLV, Ben Gurion, is the origin).
# HOW TO REFRESH after scripts/download_flights.py re-runs in trips-service: list the distinct airport_code values
# of the fixture, add each new code here, add its coordinates to agent-service/scripts/make_distances.py,
# and run that script again (it rewrites app/rules/distances.csv). Then fix the tier list below.
EXPECTED_CODES = [
    "ATH", "BER", "BGY", "BRI", "BUD", "BUS", "FCO", "GNB", "GYD", "JFK", "LCA", "LTN",
    "MAD", "MUC", "MXP", "PFO", "PRG", "SOF", "TBS", "VIT", "VRN", "WAW", "ZNZ",
]  # fmt: skip

HEADER = "airport_code,distance_km\n"


def write_csv(tmp_path, text):
    path = tmp_path / "distances.csv"
    path.write_text(text)
    return path


@pytest.fixture(scope="module")
def table():
    return load_distances()


def test_the_file_has_exactly_the_expected_codes(table):
    assert len(EXPECTED_CODES) == 23
    assert sorted(table.codes()) == sorted(EXPECTED_CODES)


@pytest.mark.parametrize("code", EXPECTED_CODES)
def test_every_value_is_a_positive_whole_decimal(table, code):
    km = table.km(code)

    assert isinstance(km, Decimal)
    assert km > 0
    assert km == km.to_integral_value()


@pytest.mark.parametrize("code", EXPECTED_CODES)
def test_every_value_works_with_distance_tier(table, code):
    assert distance_tier(table.km(code)) in (1, 2, 3)


# Exact-case lookup, no normalization. 4.8 moves the case to CONTACT when this is raised.
@pytest.mark.parametrize("code", ["XXX", "lca", "Lca", "", " LCA", "LCA ", "TLV", "LC", "LCAX"])
def test_unknown_or_badly_written_code_raises(table, code):
    with pytest.raises(UnknownAirport):
        table.km(code)


@pytest.mark.parametrize("bad", [None, 5, b"LCA"])
def test_code_that_is_not_a_string_is_a_type_error(table, bad):
    with pytest.raises(TypeError):
        table.km(bad)


def test_small_table_lookup_returns_the_stored_decimal():
    small = DistanceTable({"AAA": Decimal("1234")})

    assert small.km("AAA") == Decimal("1234")


def test_loader_reads_whole_km_text_into_decimal(tmp_path):
    loaded = load_distances(write_csv(tmp_path, HEADER + "AAA,2000\nBBB,2001\n"))

    assert loaded.km("AAA") == Decimal("2000")
    assert isinstance(loaded.km("BBB"), Decimal)


@pytest.mark.parametrize(
    "text",
    [
        "code,distance_km\nAAA,100\n",  # wrong header
        "airport_code\nAAA\n",  # a column is missing
        HEADER + "aaa,100\n",  # lowercase code
        HEADER + "AA,100\n",  # not 3 letters
        HEADER + "AAAA,100\n",  # not 3 letters
        HEADER + "A1A,100\n",  # not letters
        HEADER + ",100\n",  # empty code
        HEADER + "AAA,100\nAAA,200\n",  # duplicate code
        HEADER + "AAA,0\n",  # zero
        HEADER + "AAA,-5\n",  # negative
        HEADER + "AAA,NaN\n",  # not a number
        HEADER + "AAA,\n",  # empty distance
        HEADER + "AAA,1.5\n",  # a decimal point: the file holds whole km only
        HEADER + "AAA,abc\n",  # not a number
        HEADER + "AAA,100,extra\n",  # too many fields
    ],
)
def test_bad_csv_is_refused(tmp_path, text):
    with pytest.raises(DistancesFileError):
        load_distances(write_csv(tmp_path, text))


# The tier of every destination. These come from the user's INDEPENDENT computation (checked against OpenFlights),
# not from this project's own output. Limits are inclusive: "up to 2,000 km" is tier 1, "up to 4,500 km" is tier 2.
EXPECTED_TIER = {
    **dict.fromkeys(["ATH", "BRI", "BUS", "GYD", "LCA", "PFO", "SOF", "TBS"], 1),
    **dict.fromkeys(["BER", "BGY", "BUD", "FCO", "GNB", "LTN", "MAD", "MUC", "MXP", "PRG", "VIT", "VRN", "WAW", "ZNZ"], 2),
    "JFK": 3,
}


def test_the_tier_list_covers_exactly_the_expected_codes():
    assert sorted(EXPECTED_TIER) == sorted(EXPECTED_CODES)


@pytest.mark.parametrize("code", EXPECTED_CODES)
def test_tier_of_every_destination(table, code):
    assert distance_tier(table.km(code)) == EXPECTED_TIER[code]


# Five values checked by hand with a DIFFERENT method from the script (which uses haversine and float):
# the spherical law of cosines in Decimal (45 digits, no float), on the same points and R = 6371.0088 km:
#   cos c = sin(phi1) sin(phi2) + cos(phi1) cos(phi2) cos(dlambda);  c = acos(cos c);  d = R * c.
# phi1 is TLV (32.011398, 34.8867); sin(phi1) = 0.5300880 and cos(phi1) = 0.8479427 in every line.
# The CSV holds d rounded UP to a whole km. The working below is shown to 7 decimals.
HAND_CHECKS = [
    # BRI (41.138901, 16.760599), closest to the 2,000 limit (about 95 km under it)
    #   phi2 = 0.7180093, dlambda = -18.126101 deg = -0.3163601 rad
    #   sin phi2 = 0.6578867, cos phi2 = 0.7531169, cos dlambda = 0.9503741
    #   cos c = 0.5300880*0.6578867 + 0.8479427*0.7531169*0.9503741 = 0.9556467
    #   c = 0.2989486 rad, d = 6371.0088 * 0.2989486 = 1904.604 km -> up: 1905, tier 1
    ("BRI", "1904.604", 1905),
    # BUD (47.43018, 19.262393), the closest above the 2,000 limit (about 165 km over it)
    #   phi2 = 0.8278128, dlambda = -15.624307 deg = -0.2726956 rad
    #   sin phi2 = 0.7364535, cos phi2 = 0.6764881, cos dlambda = 0.9630484
    #   cos c = 0.5300880*0.7364535 + 0.8479427*0.6764881*0.9630484 = 0.9428120
    #   c = 0.3398280 rad, d = 6371.0088 * 0.3398280 = 2165.047 km -> up: 2166, tier 2
    ("BUD", "2165.047", 2166),
    # ZNZ (-6.22202, 39.224899), closest to the 4,500 limit (about 224 km under it)
    #   phi2 = -0.1085947, dlambda = 4.338199 deg = 0.0757159 rad
    #   sin phi2 = -0.1083814, cos phi2 = 0.9941094, cos dlambda = 0.9971349
    #   cos c = 0.5300880*(-0.1083814) + 0.8479427*0.9941094*0.9971349 = 0.7830810
    #   c = 0.6711919 rad, d = 6371.0088 * 0.6711919 = 4276.169 km -> up: 4277, tier 2
    ("ZNZ", "4276.169", 4277),
    # LCA (34.875099, 33.624901), the shortest flight
    #   phi2 = 0.6086853, dlambda = -1.261799 deg = -0.0220225 rad
    #   sin phi2 = 0.5717894, cos phi2 = 0.8204005, cos dlambda = 0.9997575
    #   cos c = 0.5300880*0.5717894 + 0.8479427*0.8204005*0.9997575 = 0.9985825
    #   c = 0.0532506 rad, d = 6371.0088 * 0.0532506 = 339.260 km -> up: 340, tier 1
    ("LCA", "339.260", 340),
    # JFK (40.639447, -73.779317), the longest flight
    #   phi2 = 0.7092922, dlambda = -108.666017 deg = -1.8965798 rad
    #   sin phi2 = 0.6512968, cos phi2 = 0.7588231, cos dlambda = -0.3200511
    #   cos c = 0.5300880*0.6512968 + 0.8479427*0.7588231*(-0.3200511) = 0.1393114
    #   c = 1.4310303 rad, d = 6371.0088 * 1.4310303 = 9117.107 km -> up: 9118, tier 3
    ("JFK", "9117.107", 9118),
]


@pytest.mark.parametrize("code,by_hand,rounded_up", HAND_CHECKS)
def test_five_values_checked_by_hand(table, code, by_hand, rounded_up):
    # The rounding rule: UP to a whole km, never half up.
    assert Decimal(by_hand).to_integral_value(rounding=ROUND_CEILING) == rounded_up
    assert table.km(code) == Decimal(rounded_up)


def test_the_hand_checks_include_the_three_closest_to_a_limit():
    assert {"BRI", "BUD", "ZNZ"} <= {code for code, _, _ in HAND_CHECKS}
