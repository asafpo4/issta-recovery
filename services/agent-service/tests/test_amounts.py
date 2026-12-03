from decimal import Decimal

import pytest

from app.rules.amounts import AmountsFileError, AmountsNotFound, AmountsTable, TierAmounts, load_amounts

HEADER = "year,tier,refund_nis,compensation_nis\n"


def write_csv(tmp_path, text):
    path = tmp_path / "amounts.csv"
    path.write_text(text)
    return path


def test_shipped_file_has_the_2026_amounts():
    table = load_amounts()

    assert table.get(2026, 1) == TierAmounts(refund=Decimal("920"), compensation=Decimal("1530"))
    assert table.get(2026, 2) == TierAmounts(refund=Decimal("1840"), compensation=Decimal("2450"))
    assert table.get(2026, 3) == TierAmounts(refund=Decimal("3060"), compensation=Decimal("3670"))


def test_shipped_refunds_are_per_passenger_for_the_whole_ticket():
    # Spec line 20: the 920 / 1,840 / 3,060 NIS price "covers the whole ticket" (both legs), per passenger.
    # No leg factor is in the table: 4.8 applies it (outbound 1, return 1/2). So the numbers are the whole price.
    table = load_amounts()

    assert [table.get(2026, tier).refund for tier in (1, 2, 3)] == [Decimal("920"), Decimal("1840"), Decimal("3060")]


def test_shipped_amounts_are_decimal_never_float():
    amounts = load_amounts().get(2026, 1)

    assert isinstance(amounts.refund, Decimal)
    assert isinstance(amounts.compensation, Decimal)


@pytest.mark.parametrize("year", [2025, 2027])
def test_a_year_not_in_the_shipped_file_raises_and_never_falls_back(year):
    with pytest.raises(AmountsNotFound):
        load_amounts().get(year, 1)


def test_a_tier_not_in_the_table_raises():
    table = AmountsTable({(2026, 1): TierAmounts(Decimal("1"), Decimal("2"))})

    with pytest.raises(AmountsNotFound):
        table.get(2026, 2)


def test_loader_reads_text_into_exact_decimals(tmp_path):
    table = load_amounts(write_csv(tmp_path, HEADER + "2030,1,920.50,1530.25\n"))

    assert table.get(2030, 1) == TierAmounts(Decimal("920.50"), Decimal("1530.25"))


@pytest.mark.parametrize(
    "text",
    [
        "year,tier,refund_nis\n2026,1,920\n",  # a column is missing
        HEADER + "twenty,1,920,1530\n",  # year is not a number
        HEADER + "2026,4,920,1530\n",  # tier outside 1..3
        HEADER + "2026,1,abc,1530\n",  # amount is not a number
        HEADER + "2026,1,-5,1530\n",  # negative amount
        HEADER + "2026,1,NaN,1530\n",  # not finite
        HEADER + "2026,1,920,1530\n2026,1,920,1530\n",  # the same (year, tier) twice
        HEADER + "2026,1,,1530\n",  # empty amount
    ],
)
def test_loader_refuses_a_bad_file(tmp_path, text):
    with pytest.raises(AmountsFileError):
        load_amounts(write_csv(tmp_path, text))
