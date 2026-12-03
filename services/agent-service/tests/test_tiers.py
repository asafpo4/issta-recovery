from decimal import Decimal

import pytest

from app.rules.tiers import TIER_LIMITS_KM, distance_tier


def test_tier_limits_are_2000_and_4500_km():
    assert TIER_LIMITS_KM == (Decimal("2000"), Decimal("4500"))


@pytest.mark.parametrize(
    "km,tier",
    [
        ("0", 1),
        ("1999.99", 1),
        ("2000", 1),  # "up to 2,000 km" includes 2,000
        ("2000.01", 2),
        ("4499.99", 2),
        ("4500", 2),  # "up to 4,500 km" includes 4,500
        ("4500.01", 3),
        ("12000", 3),
    ],
)
def test_distance_tier_boundaries(km, tier):
    assert distance_tier(Decimal(km)) == tier


def test_negative_distance_is_refused():
    with pytest.raises(ValueError):
        distance_tier(Decimal("-1"))


@pytest.mark.parametrize("bad", [2000.0, 2000, "2000"])
def test_distance_that_is_not_a_decimal_is_refused(bad):
    with pytest.raises(TypeError):
        distance_tier(bad)
