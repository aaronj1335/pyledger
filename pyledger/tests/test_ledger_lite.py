import contextlib
import datetime
import io
import math
from decimal import Decimal

from ..ledger import (
    AccountBalance,
    Ledger,
    LedgerLoadError,
    Lot,
    SnapshotBuilder,
    add_to_lots,
    cost_basis,
    transaction_is_in_window,
)
from ..types import Cost


def test_snapshot_builder_and_paging() -> None:
    builder: SnapshotBuilder[int] = SnapshotBuilder(200, 0)
    builder.set(0, 10)
    builder.set(130, 42)
    snap1 = builder.pages()
    assert snap1[0][0] == 10
    assert snap1[2][2] == 42
    assert builder.get(130) == 42

    builder.set(130, 99)
    snap2 = builder.pages()
    assert snap1[0] is snap2[0]
    assert snap1[2][2] == 42
    assert snap2[2][2] == 99


def test_lot_helpers() -> None:
    c1 = Cost(Decimal(100), 'USD', datetime.date(2024, 1, 1), None)
    c2 = Cost(Decimal(150), 'USD', datetime.date(2024, 2, 1), None)
    lots: dict[Cost, Decimal] = {}
    add_to_lots(lots, Decimal(10), c1)
    add_to_lots(lots, Decimal(5), c2)
    add_to_lots(lots, Decimal(-10), c1)
    assert lots == {c2: Decimal(5)}
    assert cost_basis([Lot(Decimal(5), c2)]) == Decimal(750)


def test_ledger_lite_balances_values_lots_and_trailing_prices() -> None:
    ledger = Ledger(
        contents='''\
option "operating_currency" "USD"
2024-01-01 open Assets:Cash USD
2024-01-01 open Assets:Stock HOOL
2024-01-01 open Equity:Opening
2024-01-01 open Income:Gains USD

2024-01-01 price HOOL 100.00 USD
2024-01-10 price HOOL 120.00 USD
2024-02-01 price HOOL 150.00 USD

2024-01-01 * "Fund"
  Assets:Cash     1000.00 USD
  Equity:Opening -1000.00 USD

2024-01-02 * "Buy" #invest ^trade-1
  Assets:Stock      5 HOOL {100.00 USD}
  Assets:Cash    -500.00 USD

2024-01-15 * "Sell"
  Assets:Stock     -2 HOOL {100.00 USD} @ 120.00 USD
  Assets:Cash     240.00 USD
  Income:Gains    -40.00 USD
''',
    )
    assert ledger.base_currency == 'USD'
    assert len(ledger.transactions_lite) == 3

    buy = ledger.transactions_lite[1]
    assert buy.tags == frozenset({'invest'})
    assert buy.links == frozenset({'trade-1'})
    assert buy.has_account('Assets:Stock')
    assert buy.has_account(ledger.account_index('Assets:Stock'))
    assert not buy.has_account('Income:Gains')
    assert math.isclose(buy.postings[0].total_cost(), 500.0)

    lots_after_buy = ledger.lots_for_account(
        'Assets:Stock', through_transaction_index=1,
    )
    assert len(lots_after_buy) == 1
    assert lots_after_buy[0].units == Decimal(5)

    lots_final = ledger.lots_for_account('Assets:Stock')
    assert len(lots_final) == 1
    assert lots_final[0].units == Decimal(3)

    assert ledger.closest_price_for_date(
        'HOOL', datetime.date(2024, 1, 5),
    ).amount.number == Decimal('100.00')
    assert ledger.closest_price_for_date(
        'HOOL', datetime.date(2024, 1, 6),
    ).amount.number == Decimal('120.00')

    rows = ledger.transactions_with_values
    assert len(rows) == 4
    assert not rows[2].is_price_only
    assert rows[2].balances['Assets:Stock'] == AccountBalance(3.0, 300.0)
    assert rows[2].balances['Assets:Cash'] == AccountBalance(740.0, 740.0)
    assert math.isclose(rows[2].values['Assets:Stock'], 360.0)

    assert rows[3].is_price_only
    assert rows[3].date == datetime.date(2024, 2, 1)
    assert math.isclose(rows[3].values['Assets:Stock'], 450.0)

    stock_txns = list(ledger.transactions_for_accounts(['Assets:Stock']))
    assert len(stock_txns) == 2

    bal_rows = list(
        ledger.balances(
            ['Assets:Stock'],
            start=datetime.date(2024, 1, 10),
            end=datetime.date(2024, 1, 20),
        ),
    )
    assert len(bal_rows) == 1
    assert math.isclose(bal_rows[0].units, -2.0)
    assert bal_rows[0].currency == 'HOOL'
    assert math.isclose(bal_rows[0].cost, -200.0)
    assert math.isclose(bal_rows[0].total_cost, -200.0)
    assert math.isclose(bal_rows[0].total_value, -140.0)
    assert transaction_is_in_window(
        buy, datetime.date(2024, 1, 1), datetime.date(2024, 1, 3),
    )


def test_ledger_strict_vs_non_strict() -> None:
    bad = '2024-01-01 * "missing open"\n  Assets:A 10 USD\n  Assets:B -10 USD\n'
    non_strict = Ledger(contents=bad, strict=False)
    stderr_buf = io.StringIO()
    with contextlib.redirect_stderr(stderr_buf):
        assert len(non_strict.errors) == 2
    assert 'Invalid reference to unknown account' in stderr_buf.getvalue()

    strict_ledger = Ledger(contents=bad, strict=True)
    try:
        _ = strict_ledger.directives
    except LedgerLoadError as exc:
        assert len(exc.errors) == 2
    else:
        raise AssertionError('Expected LedgerLoadError in strict mode')
