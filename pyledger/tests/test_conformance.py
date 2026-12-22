import textwrap
import time
from decimal import Decimal
from typing import Any

from beancount import loader as bc_loader

from .. import loader as pl_loader
from ..types import (
    Balance,
    Close,
    Commodity,
    Custom,
    Document,
    Event,
    Note,
    Open,
    Pad,
    Price,
    Query,
    Transaction,
)


def _normalize_amount(amt: Any) -> tuple[Decimal | None, str | None] | None:
    if amt is None:
        return None
    return (amt.number, amt.currency)


def _normalize_cost(cost: Any) -> tuple[Any, ...] | None:
    if cost is None:
        return None
    return (cost.number, cost.currency, cost.date, cost.label)


def _normalize_entry(entry: Any) -> tuple[Any, ...]:
    cls_name = type(entry).__name__
    if isinstance(entry, Transaction) or cls_name == 'Transaction':
        postings = tuple(
            (
                p.account,
                _normalize_amount(p.units),
                _normalize_cost(p.cost),
                _normalize_amount(p.price),
                p.flag,
            )
            for p in entry.postings
        )
        return (
            'Transaction',
            entry.date,
            entry.flag,
            entry.payee,
            entry.narration,
            frozenset(entry.tags),
            frozenset(entry.links),
            postings,
        )
    if isinstance(entry, Open) or cls_name == 'Open':
        return (
            'Open',
            entry.date,
            entry.account,
            tuple(entry.currencies) if entry.currencies else None,
            entry.booking.name if entry.booking else None,
        )
    if isinstance(entry, Close) or cls_name == 'Close':
        return ('Close', entry.date, entry.account)
    if isinstance(entry, Balance) or cls_name == 'Balance':
        return (
            'Balance',
            entry.date,
            entry.account,
            _normalize_amount(entry.amount),
            entry.tolerance,
            _normalize_amount(entry.diff_amount),
        )
    if isinstance(entry, Pad) or cls_name == 'Pad':
        return ('Pad', entry.date, entry.account, entry.source_account)
    if isinstance(entry, Commodity) or cls_name == 'Commodity':
        return ('Commodity', entry.date, entry.currency)
    if isinstance(entry, Price) or cls_name == 'Price':
        return ('Price', entry.date, entry.currency, _normalize_amount(entry.amount))
    if isinstance(entry, Note) or cls_name == 'Note':
        return (
            'Note',
            entry.date,
            entry.account,
            entry.comment,
            frozenset(entry.tags or ()),
            frozenset(entry.links or ()),
        )
    if isinstance(entry, Event) or cls_name == 'Event':
        return ('Event', entry.date, entry.type, entry.description)
    if isinstance(entry, Query) or cls_name == 'Query':
        return ('Query', entry.date, entry.name, entry.query_string)
    if isinstance(entry, Document) or cls_name == 'Document':
        return ('Document', entry.date, entry.account, entry.filename)
    if isinstance(entry, Custom) or cls_name == 'Custom':
        return (
            'Custom',
            entry.date,
            entry.type,
            tuple(
                _normalize_amount(v.value)
                if type(v.value).__name__ == 'Amount'
                else v.value
                for v in entry.values
            ),
        )
    return (cls_name, entry.date)


def _assert_matches_beancount(ledger_text: str) -> None:
    src = textwrap.dedent(ledger_text)
    pl_entries, pl_errors, _ = pl_loader.load_string(src)
    bc_entries, bc_errors, _ = bc_loader.load_string(src)
    assert [_normalize_entry(e) for e in pl_entries] == [
        _normalize_entry(e) for e in bc_entries
    ]
    assert [(type(e).__name__, e.message) for e in pl_errors] == [
        (type(e).__name__, e.message) for e in bc_errors
    ]


def test_conformance_valid_complex_ledger() -> None:
    _assert_matches_beancount('''\
        option "operating_currency" "USD"
        option "inferred_tolerance_default" "USD:0.005"
        plugin "beancount.plugins.implicit_prices"

        2024-01-01 open Assets:Cash USD
        2024-01-01 open Assets:Brokerage:HOOL HOOL "FIFO"
        2024-01-01 open Assets:Brokerage:Cash USD
        2024-01-01 open Equity:Opening
        2024-01-01 open Expenses:Fees USD
        2024-01-01 open Income:Gains USD
        2024-01-01 commodity USD
        2024-01-01 commodity HOOL

        2024-01-02 pad Assets:Cash Equity:Opening
        2024-01-03 balance Assets:Cash 10000.00 USD

        pushtag #q1
        2024-01-05 * "Broker" "Buy lot 1" ^t1
          Assets:Brokerage:HOOL   10 HOOL {100.00 # 5.00 USD}
          Assets:Cash            -1005.00 USD

        2024-01-10 * "Broker" "Buy lot 2"
          Assets:Brokerage:HOOL   10 HOOL {{1200.00 USD}}
          Assets:Cash            -1200.00 USD
        poptag #q1

        2024-02-01 * "Broker" "Sell FIFO"
          Assets:Brokerage:HOOL  -15 HOOL {} @ 150.00 USD
          Assets:Brokerage:Cash  2245.00 USD
          Expenses:Fees             5.00 USD
          Income:Gains

        2024-02-02 balance Assets:Brokerage:HOOL 5 HOOL
        2024-02-02 balance Assets:Brokerage:Cash 2245.00 USD
        2024-02-03 note Assets:Cash "Reconciled"
        2024-02-04 event "location" "Austin, TX"
        2024-02-05 query "cash" "SELECT account, sum(position)"
        2024-02-06 custom "goal" Assets:Cash 5000.00 USD TRUE
    ''')


def test_conformance_error_messages_match_beancount() -> None:
    error_ledgers = [
        '''\
        2024-01-01 open Assets:A
        2024-01-02 open Assets:A
        ''',
        '''\
        2024-01-01 open Assets:A
        2024-01-02 close Assets:A
        2024-01-03 close Assets:A
        ''',
        '''\
        2024-01-01 close Assets:Missing
        ''',
        '''\
        2024-01-01 open Assets:A USD
        2024-01-01 open Assets:B
        2024-01-02 * "bad currency"
          Assets:A  10 EUR
          Assets:B -10 EUR
        ''',
        '''\
        2024-01-01 open Assets:A
        2024-01-01 open Assets:B
        2024-01-02 * "unbalanced"
          Assets:A  10.00 USD
          Assets:B  -9.00 USD
        ''',
        '''\
        2024-01-01 open Assets:A
        2024-01-02 balance Assets:A 100.00 USD
        ''',
        '''\
        2024-01-01 open Assets:A
        2024-01-01 open Equity:Opening
        2024-01-02 pad Assets:A Equity:Opening
        ''',
        '''\
        2024-01-01 open Assets:Stock
        2024-01-01 open Assets:Cash
        2024-01-02 * "buy 1"
          Assets:Stock  10 HOOL {100 USD}
          Assets:Cash -1000 USD
        2024-01-03 * "buy 2"
          Assets:Stock  10 HOOL {120 USD}
          Assets:Cash -1200 USD
        2024-01-04 * "ambiguous"
          Assets:Stock  -5 HOOL {}
          Assets:Cash
        ''',
        '''\
        2024-01-01 open Assets:A
        2024-01-01 open Assets:B
        2024-01-01 open Assets:C
        2024-01-02 * "two autos"
          Assets:A 10 USD
          Assets:B
          Assets:C
        ''',
        '''\
        2024-01-01 open Assets:Stock
        2024-01-01 open Assets:Cash
        2024-01-02 * "neg cost"
          Assets:Stock 10 HOOL {-5 USD}
          Assets:Cash  50 USD
        ''',
    ]
    for ledger_text in error_ledgers:
        _assert_matches_beancount(ledger_text)


def test_conformance_tolerances_conversions_and_custom_roots() -> None:
    _assert_matches_beancount('''\
        option "name_assets" "Actifs"
        option "name_equity" "Capitaux"
        option "name_expenses" "Depenses"
        option "infer_tolerance_from_cost" "TRUE"
        option "inferred_tolerance_default" "*:0.005"

        2024-01-01 open Actifs:Banque:Épargne EUR
        2024-01-01 open Actifs:Bourse HOOL "HIFO"
        2024-01-01 open Capitaux:Ouverture
        2024-01-01 open Depenses:Frais EUR

        2024-01-02 * "Open"
          Actifs:Banque:Épargne  5000.00 EUR
          Capitaux:Ouverture    -5000.00 EUR

        2024-01-03 * "FX conversion"
          Actifs:Banque:Épargne  -110.00 EUR @@ 120.00 USD
          Capitaux:Ouverture      120.00 USD

        2024-01-04 * "Buy lot 1"
          Actifs:Bourse           10 HOOL {100.00 EUR}
          Actifs:Banque:Épargne -1000.00 EUR

        2024-01-05 * "Buy lot 2"
          Actifs:Bourse           10 HOOL {130.00 EUR}
          Actifs:Banque:Épargne -1300.00 EUR

        2024-01-06 * "Sell HIFO"
          Actifs:Bourse           -5 HOOL {} @ 140.00 EUR
          Actifs:Banque:Épargne  700.00 EUR
          Depenses:Frais
    ''')


def test_performance_load_2000_transactions() -> None:
    lines = [
        '2020-01-01 open Assets:Checking USD',
        '2020-01-01 open Expenses:Food USD',
        '2020-01-01 open Expenses:Travel USD',
    ]
    for i in range(2000):
        day = (i % 28) + 1
        month = ((i // 28) % 12) + 1
        year = 2020 + (i // 336)
        acct = 'Expenses:Food' if i % 2 == 0 else 'Expenses:Travel'
        lines.append(
            f'{year:04d}-{month:02d}-{day:02d} * "Merchant {i}" "Item {i}"\n'
            f'  Assets:Checking  -{(i % 100) + 1}.25 USD\n'
            f'  {acct}            {(i % 100) + 1}.25 USD',
        )
    src = '\n'.join(lines) + '\n'

    t0 = time.perf_counter()
    entries, errors, _ = pl_loader.load_string(src)
    elapsed = time.perf_counter() - t0
    assert not errors
    assert len(entries) == 2003
    assert elapsed < 2.0, f'Expected fast load (<2.0s), took {elapsed:.3f}s'
