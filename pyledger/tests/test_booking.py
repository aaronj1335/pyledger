import datetime
from decimal import Decimal

from ..loader import load_string
from ..types import (
    AmbiguousMatchError,
    Amount,
    CategorizationError,
    Cost,
    InterpolationError,
    ReductionError,
    Transaction,
)


def _txns(src: str) -> tuple[list[Transaction], list[object]]:
    entries, errors, _opts = load_string(src, dedent=True)
    return [e for e in entries if isinstance(e, Transaction)], list(errors)


def test_booking_auto_posting_multi_currency() -> None:
    txns, errors = _txns('''\
        2024-01-01 open Assets:Cash
        2024-01-01 open Expenses:Misc

        2024-01-02 * "multi"
          Assets:Cash   -10 USD
          Assets:Cash   -20 EUR
          Expenses:Misc
    ''')
    assert not errors
    assert len(txns) == 1
    assert [(p.account, p.units) for p in txns[0].postings] == [
        ('Assets:Cash', Amount(Decimal(-10), 'USD')),
        ('Expenses:Misc', Amount(Decimal(10), 'USD')),
        ('Assets:Cash', Amount(Decimal(-20), 'EUR')),
        ('Expenses:Misc', Amount(Decimal(20), 'EUR')),
    ]


def test_booking_interpolate_cost_per_and_total_and_price() -> None:
    txns, errors = _txns('''\
        2024-01-01 open Assets:Cash
        2024-01-01 open Assets:Stock
        2024-01-01 open Expenses:Fees

        2024-01-02 * "infer cost per"
          Assets:Stock   10 HOOL {}
          Assets:Cash   -1000 USD

        2024-01-03 * "infer cost total"
          Assets:Stock   10 HOOL {100 # USD}
          Assets:Cash   -1050 USD

        2024-01-04 * "infer price"
          Assets:Stock   10 EUR @ USD
          Assets:Cash   -11.50 USD
    ''')
    assert not errors
    assert txns[0].postings[0].cost == Cost(
        Decimal(100), 'USD', datetime.date(2024, 1, 2), None,
    )
    assert txns[1].postings[0].cost == Cost(
        Decimal(105), 'USD', datetime.date(2024, 1, 3), None,
    )
    assert txns[2].postings[0].price == Amount(Decimal('1.15'), 'USD')


def test_booking_strict_exact_total_and_ambiguous() -> None:
    txns, errors = _txns('''\
        2024-01-01 open Assets:Cash
        2024-01-01 open Assets:Stock
        2024-01-01 open Income:Gains

        2024-01-02 * "buy 1"
          Assets:Stock   10 HOOL {100 USD}
          Assets:Cash   -1000 USD

        2024-01-03 * "buy 2"
          Assets:Stock    5 HOOL {120 USD}
          Assets:Cash    -600 USD

        2024-01-04 * "sell all via total-sum match"
          Assets:Stock  -15 HOOL {} @ 130 USD
          Assets:Cash    1950 USD
          Income:Gains
    ''')
    assert not errors
    sell = txns[2]
    assert len(sell.postings) == 4
    assert sell.postings[0].units == Amount(Decimal(-10), 'HOOL')
    assert sell.postings[0].cost == Cost(
        Decimal(100), 'USD', datetime.date(2024, 1, 2), None,
    )
    assert sell.postings[1].units == Amount(Decimal(-5), 'HOOL')
    assert sell.postings[1].cost == Cost(
        Decimal(120), 'USD', datetime.date(2024, 1, 3), None,
    )
    assert sell.postings[3].units == Amount(Decimal(-350), 'USD')

    _txns_amb, amb_errors = _txns('''\
        2024-01-01 open Assets:Cash
        2024-01-01 open Assets:Stock
        2024-01-02 * "buy 1"
          Assets:Stock   10 HOOL {100 USD}
          Assets:Cash   -1000 USD
        2024-01-03 * "buy 2"
          Assets:Stock   10 HOOL {120 USD}
          Assets:Cash   -1200 USD
        2024-01-04 * "ambiguous sell"
          Assets:Stock   -5 HOOL {}
          Assets:Cash
    ''')
    assert any(isinstance(e, AmbiguousMatchError) for e in amb_errors)


def test_booking_methods_fifo_lifo_hifo_strict_with_size_none_average() -> None:
    def _run(method: str) -> tuple[list[Transaction], list[object]]:
        return _txns(f'''\
            2024-01-01 open Assets:Cash
            2024-01-01 open Assets:Stock "{method}"
            2024-01-01 open Income:Gains
            2024-01-02 * "lot 1"
              Assets:Stock   10 HOOL {{100 USD}}
              Assets:Cash   -1000 USD
            2024-01-03 * "lot 2"
              Assets:Stock   15 HOOL {{150 USD}}
              Assets:Cash   -2250 USD
            2024-01-04 * "lot 3"
              Assets:Stock   10 HOOL {{120 USD}}
              Assets:Cash   -1200 USD
            2024-01-05 * "sell"
              Assets:Stock  -15 HOOL {{}} @ 200 USD
              Assets:Cash    3000 USD
              Income:Gains
        ''')

    fifo_txns, fifo_err = _run('FIFO')
    assert not fifo_err
    assert [
        (p.units.number, p.cost.number)
        for p in fifo_txns[3].postings
        if p.cost is not None
    ] == [(Decimal(-10), Decimal(100)), (Decimal(-5), Decimal(150))]

    lifo_txns, lifo_err = _run('LIFO')
    assert not lifo_err
    assert [
        (p.units.number, p.cost.number)
        for p in lifo_txns[3].postings
        if p.cost is not None
    ] == [(Decimal(-10), Decimal(120)), (Decimal(-5), Decimal(150))]

    hifo_txns, hifo_err = _run('HIFO')
    assert not hifo_err
    assert [
        (p.units.number, p.cost.number)
        for p in hifo_txns[3].postings
        if p.cost is not None
    ] == [(Decimal(-15), Decimal(150))]

    sws_txns, sws_err = _run('STRICT_WITH_SIZE')
    assert not sws_err
    assert [
        (p.units.number, p.cost.number)
        for p in sws_txns[3].postings
        if p.cost is not None
    ] == [(Decimal(-15), Decimal(150))]

    _avg_txns, avg_err = _run('AVERAGE')
    assert any(
        isinstance(e, AmbiguousMatchError)
        and 'AVERAGE method is not supported' in e.message
        for e in avg_err
    )


def test_booking_errors_no_match_zero_and_negative_cost() -> None:
    _, no_match = _txns('''\
        2024-01-01 open Assets:Cash
        2024-01-01 open Assets:Stock
        2024-01-02 * "buy"
          Assets:Stock   10 HOOL {100 USD}
          Assets:Cash   -1000 USD
        2024-01-03 * "bad sell"
          Assets:Stock   -5 HOOL {999 USD}
          Assets:Cash    4995 USD
    ''')
    assert any(isinstance(e, ReductionError) for e in no_match)

    _, neg_cost = _txns('''\
        2024-01-01 open Assets:Cash
        2024-01-01 open Assets:Stock
        2024-01-02 * "neg cost"
          Assets:Stock   10 HOOL {-10 USD}
          Assets:Cash   100 USD
    ''')
    assert any(
        isinstance(e, InterpolationError) and 'Cost is negative' in e.message
        for e in neg_cost
    )

    _, zero_units = _txns('''\
        2024-01-01 open Assets:Cash
        2024-01-01 open Assets:Stock
        2024-01-02 * "zero units"
          Assets:Stock   0 HOOL {10 USD}
          Assets:Cash    0 USD
    ''')
    assert any(
        isinstance(e, InterpolationError) and 'Amount is zero' in e.message
        for e in zero_units
    )

    _, too_many_auto = _txns('''\
        2024-01-01 open Assets:A
        2024-01-01 open Assets:B
        2024-01-01 open Assets:C
        2024-01-02 * "two autos"
          Assets:A  10 USD
          Assets:B
          Assets:C
    ''')
    assert any(isinstance(e, CategorizationError) for e in too_many_auto)
