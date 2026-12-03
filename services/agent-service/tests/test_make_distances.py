"""The one-off script that made distances.csv: the maths and the ROUND UP rule.

Ceiling, not half up: the tier limits are whole numbers and inclusive ("up to 2,000"), so
d <= 2000 exactly when ceil(d) <= 2000. Ceiling never gives a wrong tier, half up can.
"""

import math
from decimal import Decimal

import pytest

from scripts.make_distances import EARTH_RADIUS_KM, exact_distance_km, round_up_km


def test_earth_radius_is_the_iugg_mean_radius():
    assert EARTH_RADIUS_KM == Decimal("6371.0088")


@pytest.mark.parametrize(
    "exact,rounded",
    [
        (2000.0, 2000),  # exactly on the limit: tier 1 ("up to 2,000")
        (1999.999, 2000),
        (2000.001, 2001),  # just above the limit: 2001, tier 2
        (4500.0, 4500),
        (4500.0001, 4501),
        (0.2, 1),
        (1234.0, 1234),
    ],
)
def test_round_up_to_a_whole_km(exact, rounded):
    assert round_up_km(exact) == rounded
    assert isinstance(round_up_km(exact), int)


def test_a_quarter_of_the_equator():
    # (0, 0) to (0, 90): a quarter of the circumference, 2 * pi * R / 4.
    expected = 2 * math.pi * float(EARTH_RADIUS_KM) / 4

    assert exact_distance_km(Decimal("0"), Decimal("0"), Decimal("0"), Decimal("90")) == pytest.approx(expected, rel=1e-9)


def test_pole_to_equator_is_a_quarter_of_a_meridian():
    expected = 2 * math.pi * float(EARTH_RADIUS_KM) / 4

    assert exact_distance_km(Decimal("90"), Decimal("0"), Decimal("0"), Decimal("45")) == pytest.approx(expected, rel=1e-9)


def test_same_point_is_zero_and_the_distance_is_symmetric():
    a, b = (Decimal("32.0"), Decimal("34.9")), (Decimal("40.6"), Decimal("-73.8"))

    assert exact_distance_km(*a, *a) == 0
    assert exact_distance_km(*a, *b) == pytest.approx(exact_distance_km(*b, *a), rel=1e-12)


def test_the_script_does_not_use_the_network():
    import scripts.make_distances as script

    with open(script.__file__) as handle:
        source = handle.read()
    for word in ("urllib", "requests", "httpx", "socket", "boto3"):
        assert word not in source
