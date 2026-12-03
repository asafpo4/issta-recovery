"""Distance tiers. Pure code: no network, no database."""

from decimal import Decimal

# Spec line 67: "up to 2,000 km / 4,500 km / longer". "Up to" includes the limit itself.
TIER_LIMITS_KM: tuple[Decimal, Decimal] = (Decimal("2000"), Decimal("4500"))


def distance_tier(distance_km: Decimal) -> int:
    """Tier 1 up to 2,000 km, tier 2 up to 4,500 km, tier 3 longer. Decimal only, never a float."""
    if not isinstance(distance_km, Decimal):
        raise TypeError("the distance must be a Decimal")
    if distance_km < 0:
        raise ValueError("the distance cannot be negative")
    if distance_km <= TIER_LIMITS_KM[0]:
        return 1
    if distance_km <= TIER_LIMITS_KM[1]:
        return 2
    return 3
