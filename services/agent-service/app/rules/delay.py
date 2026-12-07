"""Amounts for a flight delayed 5h to under 8h (law section 7(b)): a refund by choice, and no compensation."""

from dataclasses import replace
from datetime import datetime
from decimal import Decimal

from app.rules.amounts import AmountsTable
from app.rules.cancellation import CancellationAmounts, cancellation_amounts


def delay_amounts(passengers: int, tier: int, scheduled_time: datetime, table: AmountsTable) -> CancellationAmounts:
    """The refund of the ticket table (before the leg factor), compensation 0.

    alternative_window None means "no condition": no alternative of a delayed flight can owe compensation.
    The notice band is not used for a delay, so the notice time passed here does not matter.
    """
    base = cancellation_amounts(passengers, tier, scheduled_time, scheduled_time, table)
    return replace(base, compensation_amount=Decimal(0), alternative_window=None, half_max_late=None)
