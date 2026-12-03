"""The legal amounts by year, read from amounts.csv. Pure code: no network, no database.

One row per (year, tier). Amounts are per passenger. A year that is not in the file is an error:
there is no fallback to another year, because an old amount would underpay.
"""

import csv
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

AMOUNTS_CSV = Path(__file__).with_name("amounts.csv")
TIERS = (1, 2, 3)
COLUMNS = ("year", "tier", "refund_nis", "compensation_nis")


class AmountsNotFound(LookupError):
    """There is no row for this year and tier."""


class AmountsFileError(ValueError):
    """amounts.csv is not valid. The message has the line number, never the file contents."""


@dataclass(frozen=True)
class TierAmounts:
    """Per passenger, in NIS. The two amounts have different bases:
    - refund: the price of the WHOLE ticket (law, Schedule 3, package tour ticket price: only the distance
      column is "one way"). The leg factor is applied later (step 4.8).
    - compensation: for the CANCELLED FLIGHT only, not for the whole ticket. It follows the distance of that
      flight (law, Schedule 1, section 3(a)(4))."""

    refund: Decimal  # the deemed price of the WHOLE package ticket (spec line 20: "covers the whole ticket"), not compensation
    compensation: Decimal  # per passenger for the CANCELLED FLIGHT (Aviation Services Law, 2012, Schedule 1, section 3(a)(4))


class AmountsTable:
    def __init__(self, rows: dict[tuple[int, int], TierAmounts]) -> None:
        self._rows = dict(rows)

    def get(self, year: int, tier: int) -> TierAmounts:
        try:
            return self._rows[(year, tier)]
        except KeyError:
            raise AmountsNotFound(f"no amounts for year {year}, tier {tier}") from None


def _money(text: str, line: int, column: str) -> Decimal:
    # Text straight into Decimal: money never passes through a float.
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise AmountsFileError(f"line {line}: {column} is not a number") from None
    if not value.is_finite() or value < 0:
        raise AmountsFileError(f"line {line}: {column} must be a finite number, not below 0")
    return value


def load_amounts(path: Path = AMOUNTS_CSV) -> AmountsTable:
    rows: dict[tuple[int, int], TierAmounts] = {}
    with open(path, newline="") as handle:
        reader = csv.DictReader(handle)
        if tuple(reader.fieldnames or ()) != COLUMNS:
            raise AmountsFileError(f"the columns must be: {', '.join(COLUMNS)}")
        for record in reader:
            line = reader.line_num
            try:
                year, tier = int(record["year"]), int(record["tier"])
            except (TypeError, ValueError):
                raise AmountsFileError(f"line {line}: year and tier must be whole numbers") from None
            if tier not in TIERS:
                raise AmountsFileError(f"line {line}: tier must be 1, 2 or 3")
            if (year, tier) in rows:
                raise AmountsFileError(f"line {line}: year {year}, tier {tier} appears twice")
            rows[(year, tier)] = TierAmounts(
                refund=_money(record["refund_nis"] or "", line, "refund_nis"),
                compensation=_money(record["compensation_nis"] or "", line, "compensation_nis"),
            )
    return AmountsTable(rows)
