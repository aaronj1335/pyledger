import datetime
from decimal import Decimal

from .. import account as account_mod
from ..number import MISSING, ZERO
from ..parser import parse_string
from ..types import (
    Amount,
    Balance,
    Booking,
    Close,
    Commodity,
    CostSpec,
    Custom,
    DeprecatedError,
    Document,
    Event,
    IncompleteAmount,
    Note,
    Open,
    Pad,
    ParserError,
    ParserSyntaxError,
    Price,
    Query,
    RawTransaction,
    Transaction,
    ValueType,
)


def test_parse_all_twelve_directives() -> None:
    src = '''\
2024-01-01 open Assets:Checking USD "STRICT"
2024-01-01 open Expenses:Food
2024-01-01 commodity USD
2024-01-02 pad Assets:Checking Equity:Opening
2024-01-03 balance Assets:Checking 100.00 ~ 0.05 USD
2024-01-04 * "Grocery" "Apples" #food ^receipt-1
  Assets:Checking  -10.00 USD
  Expenses:Food     10.00 USD
2024-01-05 note Assets:Checking "Checked statement" #note-tag ^note-link
2024-01-06 event "location" "Seattle, USA"
2024-01-07 query "monthly" "SELECT sum(position)"
2024-01-08 price HOOL 150.25 USD
2024-01-09 document Assets:Checking "/tmp/stmt.pdf" #doc-tag ^doc-link
2024-01-10 custom "budget" Expenses:Food TRUE 500.00 USD 2024-01-31 42
2024-12-31 close Expenses:Food
'''
    entries, errors, _opts = parse_string(src)
    assert not errors
    assert len(entries) == 13
    assert isinstance(entries[0], Open)
    assert entries[0].currencies == ['USD']
    assert entries[0].booking == Booking.STRICT
    assert isinstance(entries[2], Commodity)
    assert isinstance(entries[3], Pad)
    assert isinstance(entries[4], Balance)
    assert entries[4].tolerance == Decimal('0.05')
    assert isinstance(entries[5], Transaction)
    assert entries[5].payee == 'Grocery'
    assert entries[5].narration == 'Apples'
    assert entries[5].tags == frozenset({'food'})
    assert entries[5].links == frozenset({'receipt-1'})
    assert isinstance(entries[6], Note)
    assert entries[6].tags == frozenset({'note-tag'})
    assert entries[6].links == frozenset({'note-link'})
    assert isinstance(entries[7], Event)
    assert isinstance(entries[8], Query)
    assert isinstance(entries[9], Price)
    assert entries[9].amount == Amount(Decimal('150.25'), 'USD')
    assert isinstance(entries[10], Document)
    assert entries[10].tags == frozenset({'doc-tag'})
    assert isinstance(entries[11], Custom)
    assert entries[11].values == [
        ValueType('Expenses:Food', account_mod.TYPE),
        ValueType(True, bool),
        ValueType(Amount(Decimal('500.00'), 'USD'), Amount),
        ValueType(datetime.date(2024, 1, 31), datetime.date),
        ValueType(Decimal(42), Decimal),
    ]
    assert isinstance(entries[12], Close)


def test_parse_arithmetic_expressions() -> None:
    src = '''\
2024-01-01 * "math"
  Assets:Cash    (10 + 2 * 3 - 4 / 2) USD
  Expenses:Test  -(14) USD
'''
    entries, errors, _opts = parse_string(src)
    assert not errors
    txn = entries[0]
    assert isinstance(txn, Transaction)
    assert txn.postings[0].units == Amount(Decimal(14), 'USD')
    assert txn.postings[1].units == Amount(Decimal(-14), 'USD')


def test_parse_pushtag_poptag_and_pushmeta_popmeta() -> None:
    src = '''\
pushtag #trip
pushmeta source: "bank"
2024-01-01 * "hotel"
  Assets:Cash   -100 USD
  Expenses:Trip  100 USD
popmeta source:
poptag #trip
2024-01-02 * "local"
  Assets:Cash   -10 USD
  Expenses:Food  10 USD
'''
    entries, errors, _opts = parse_string(src)
    assert not errors
    t1, t2 = entries[0], entries[1]
    assert isinstance(t1, Transaction)
    assert isinstance(t2, Transaction)
    assert t1.tags == frozenset({'trip'})
    assert t1.meta['source'] == 'bank'
    assert t2.tags == frozenset()
    assert 'source' not in t2.meta


def test_parse_unbalanced_tag_and_meta_errors() -> None:
    src = '''\
pushtag #open-tag
poptag #missing-tag
pushmeta k1: "v1"
popmeta k2:
'''
    _entries, errors, _opts = parse_string(src)
    messages = [e.message for e in errors]
    assert any('Attempting to pop absent tag' in m for m in messages)
    assert any('Unbalanced pushed tag' in m for m in messages)
    assert any('Attempting to pop absent metadata key' in m for m in messages)
    assert any('Unbalanced metadata key' in m for m in messages)


def test_parse_cost_specs_all_forms() -> None:
    src = '''\
2024-01-01 * "costs"
  Assets:Stock   10 HOOL {}
  Assets:Stock   10 HOOL {USD}
  Assets:Stock   10 HOOL {100 USD}
  Assets:Stock   10 HOOL {100 # 5 USD, 2024-01-01, "lot-a"}
  Assets:Stock   10 HOOL {# 5 USD}
  Assets:Stock   10 HOOL {100 # USD}
  Assets:Stock   10 HOOL {{1000 USD}}
  Assets:Stock   10 HOOL {{USD}}
'''
    entries, errors, _opts = parse_string(src)
    assert not errors
    txn = entries[0]
    assert isinstance(txn, RawTransaction)
    specs = [p.cost for p in txn.postings]
    assert specs == [
        CostSpec(MISSING, None, MISSING, None, None, False),
        CostSpec(MISSING, None, 'USD', None, None, False),
        CostSpec(Decimal(100), None, 'USD', None, None, False),
        CostSpec(
            Decimal(100), Decimal(5), 'USD',
            datetime.date(2024, 1, 1), 'lot-a', False,
        ),
        CostSpec(MISSING, Decimal(5), 'USD', None, None, False),
        CostSpec(Decimal(100), MISSING, 'USD', None, None, False),
        CostSpec(ZERO, Decimal(1000), 'USD', None, None, False),
        CostSpec(ZERO, MISSING, 'USD', None, None, False),
    ]


def test_parse_prices_total_and_errors() -> None:
    src = '''\
2024-01-01 * "prices"
  Assets:Stock   10 HOOL @@ 1500 USD
  Assets:Stock   10 HOOL @ USD
  Assets:Cash   -3000 USD
'''
    entries, errors, _opts = parse_string(src)
    assert not errors
    txn = entries[0]
    assert isinstance(txn, RawTransaction)
    assert txn.postings[0].price == Amount(Decimal(150), 'USD')
    assert txn.postings[1].price == IncompleteAmount(MISSING, 'USD')

    _, neg_errors, _ = parse_string(
        '2024-01-01 * "neg"\n  Assets:Stock 10 HOOL @ -5 USD\n  Assets:Cash 50 USD\n',
    )
    assert any(
        isinstance(e, ParserError) and 'Negative prices are not allowed' in e.message
        for e in neg_errors
    )

    _, mismatch_errors, _ = parse_string(
        '2024-01-01 * "mm"\n'
        '  Assets:Stock 10 HOOL {100 USD} @ 110 EUR\n'
        '  Assets:Cash -1000 USD\n',
    )
    assert any(
        'Cost and price currencies must match' in e.message for e in mismatch_errors
    )


def test_parse_options_validation_and_custom_roots() -> None:
    src = '''\
option "name_assets" "Actifs"
option "operating_currency" "EUR"
option "operating_currency" "USD"
option "booking_method" "FIFO"
2024-01-01 open Actifs:Banque EUR
'''
    entries, errors, opts = parse_string(src)
    assert not errors
    assert opts['name_assets'] == 'Actifs'
    assert opts['operating_currency'] == ['EUR', 'USD']
    assert opts['booking_method'] == Booking.FIFO
    assert isinstance(entries[0], Open)
    assert entries[0].account == 'Actifs:Banque'

    _, opt_errors, _ = parse_string(
        'option "unknown_opt" "1"\noption "filename" "x"\n',
    )
    assert len(opt_errors) == 2
    assert any('Invalid option' in e.message for e in opt_errors)
    assert any('may not be set' in e.message for e in opt_errors)


def test_parse_pipe_separator_deprecation() -> None:
    _, err_default, _ = parse_string('2024-01-01 * "Payee" | "Narr"\n')
    assert any(
        isinstance(e, ParserSyntaxError) and 'Pipe symbol is deprecated.' in e.message
        for e in err_default
    )

    entries, err_allowed, _ = parse_string(
        'option "allow_pipe_separator" "TRUE"\n2024-01-01 * "Payee" | "Narr"\n',
    )
    assert len(err_allowed) == 1
    assert isinstance(err_allowed[0], DeprecatedError)
    assert 'Allowing pipe separator temporarily' in err_allowed[0].message
    assert isinstance(entries[0], Transaction)
    assert entries[0].payee == 'Payee'
    assert entries[0].narration == 'Narr'


def test_parse_blank_line_breaks_transaction_and_recovers() -> None:
    src = '''\
2024-01-01 * "broken"
  Assets:Cash 10 USD

  Expenses:Food -10 USD
2024-01-02 * "ok"
  Assets:Cash -5 USD
  Expenses:Food 5 USD
'''
    entries, errors, _opts = parse_string(src)
    assert any(isinstance(e, ParserSyntaxError) for e in errors)
    assert any(
        isinstance(e, Transaction) and e.narration == 'ok' for e in entries
    )
