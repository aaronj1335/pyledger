import datetime
import tempfile
from decimal import Decimal
from pathlib import Path

from ..loader import load_file, load_string
from ..ops.summarize import balance_by_account
from ..types import (
    Amount,
    Balance,
    BalanceError,
    Document,
    DocumentError,
    LoadError,
    PadError,
    Price,
    Transaction,
)


def test_balance_assertion_pass_tolerance_and_failure() -> None:
    entries, errors, _opts = load_string(
        '''\
        2024-01-01 open Assets:Bank
        2024-01-01 open Assets:Bank:Checking
        2024-01-01 open Assets:Bank:Savings
        2024-01-01 open Equity:Opening

        2024-01-02 * "deposit"
          Assets:Bank:Checking   100.00 USD
          Assets:Bank:Savings     50.004 USD
          Equity:Opening        -150.004 USD

        2024-01-03 balance Assets:Bank:Checking 100.00 USD
        2024-01-03 balance Assets:Bank:Savings  50.00 USD
        2024-01-03 balance Assets:Bank         150.004 USD
        2024-01-04 balance Assets:Bank:Checking 105.00 ~ 5.00 USD
        2024-01-05 balance Assets:Bank:Checking 120.00 USD
        ''',
        dedent=True,
    )
    assert len(errors) == 1
    assert isinstance(errors[0], BalanceError)
    assert "Balance failed for 'Assets:Bank:Checking'" in errors[0].message
    failed = [
        e for e in entries if isinstance(e, Balance) and e.diff_amount is not None
    ]
    assert len(failed) == 1
    assert failed[0].diff_amount == Amount(Decimal('-20.00'), 'USD')


def test_pad_single_multi_currency_and_unused_and_cost_error() -> None:
    entries, errors, _opts = load_string(
        '''\
        2024-01-01 open Assets:Cash
        2024-01-01 open Assets:Unused
        2024-01-01 open Equity:Opening

        2024-01-02 pad Assets:Cash Equity:Opening
        2024-01-02 pad Assets:Unused Equity:Opening
        2024-01-05 balance Assets:Cash 250.00 USD
        2024-01-05 balance Assets:Cash 100.00 EUR
        ''',
        dedent=True,
    )
    assert len(errors) == 1
    assert isinstance(errors[0], PadError)
    assert errors[0].message == 'Unused Pad entry'
    pad_txns = [e for e in entries if isinstance(e, Transaction) and e.flag == 'P']
    assert len(pad_txns) == 2

    _, cost_pad_errors, _ = load_string(
        '''\
        2024-01-01 open Assets:Stock
        2024-01-01 open Assets:Cash
        2024-01-01 open Equity:Opening

        2024-01-02 * "buy"
          Assets:Stock   10 HOOL {100 USD}
          Assets:Cash  -1000 USD

        2024-01-03 pad Assets:Stock Equity:Opening
        2024-01-04 balance Assets:Stock 12 HOOL
        ''',
        dedent=True,
    )
    assert any(
        isinstance(e, PadError) and 'Attempt to pad an entry with cost' in e.message
        for e in cost_pad_errors
    )


def test_documents_discovery_and_missing_file_error() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        doc_dir = Path(tmpdir) / 'docs' / 'Assets' / 'Checking'
        doc_dir.mkdir(parents=True)
        stmt = doc_dir / '2024-03-15.statement.pdf'
        stmt.write_text('pdf')

        ledger_file = Path(tmpdir) / 'main.beancount'
        ledger_file.write_text(
            f'''\
option "documents" "{Path(tmpdir) / 'docs'}"
2024-01-01 open Assets:Checking
2024-03-20 document Assets:Checking "{Path(tmpdir) / 'missing.pdf'}"
''',
        )
        entries, errors, _opts = load_file(ledger_file)
        docs = [e for e in entries if isinstance(e, Document)]
        assert len(docs) == 2
        assert any(d.date == datetime.date(2024, 3, 15) for d in docs)
        assert len(errors) == 1
        assert isinstance(errors[0], DocumentError)
        assert 'File does not exist' in errors[0].message


def test_loader_includes_globs_and_duplicate_or_missing_errors() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        root = Path(tmpdir)
        sub = root / 'sub'
        sub.mkdir()
        (sub / 'a.beancount').write_text('2024-01-01 open Assets:A USD\n')
        (sub / 'b.beancount').write_text('2024-01-01 open Assets:B USD\n')
        main_file = root / 'main.beancount'
        main_file.write_text(
            '''\
include "sub/*.beancount"
include "sub/a.beancount"
include "does_not_exist/*.beancount"
''',
        )
        entries, errors, opts = load_file(main_file)
        assert len(entries) == 2
        assert len(opts['include']) == 3
        assert any(
            isinstance(e, LoadError) and 'Duplicate filename parsed' in e.message
            for e in errors
        )
        assert any(
            isinstance(e, LoadError) and 'does not match any files' in e.message
            for e in errors
        )


def test_builtin_plugins_implicit_prices_auto_leaf_one_unique() -> None:
    entries, errors, _opts = load_string(
        '''\
        plugin "beancount.plugins.implicit_prices"
        plugin "beancount.plugins.auto_accounts"

        2024-01-02 * "buy"
          Assets:Stock   10 HOOL {100 USD}
          Assets:Cash  -1000 USD
        ''',
        dedent=True,
    )
    assert not errors
    prices = [e for e in entries if isinstance(e, Price)]
    assert len(prices) == 1
    assert prices[0].currency == 'HOOL'
    assert prices[0].amount == Amount(Decimal(100), 'USD')

    _, leaf_errors, _ = load_string(
        '''\
        plugin "beancount.plugins.leafonly"
        2024-01-01 open Assets:Bank
        2024-01-01 open Assets:Bank:Checking
        2024-01-01 open Equity:Opening
        2024-01-02 * "non-leaf"
          Assets:Bank  10 USD
          Equity:Opening -10 USD
        ''',
        dedent=True,
    )
    assert any("Non-leaf account 'Assets:Bank'" in e.message for e in leaf_errors)

    _, one_errors, _ = load_string(
        '''\
        plugin "beancount.plugins.onecommodity"
        2024-01-01 open Assets:Multi
        2024-01-01 open Equity:Opening
        2024-01-02 * "two"
          Assets:Multi 10 USD
          Assets:Multi 10 EUR
          Equity:Opening
        ''',
        dedent=True,
    )
    assert any("More than one currency in account 'Assets:Multi'" in e.message
               for e in one_errors)

    _, uniq_errors, _ = load_string(
        '''\
        plugin "beancount.plugins.unique_prices"
        2024-01-02 price HOOL 100 USD
        2024-01-02 price HOOL 105 USD
        ''',
        dedent=True,
    )
    assert any('Disagreeing price entries' in e.message for e in uniq_errors)


def test_summarize_balance_by_account() -> None:
    entries, errors, _opts = load_string(
        '''\
        2024-01-01 open Assets:Checking
        2024-01-01 open Expenses:Food
        2024-01-02 * "lunch"
          Assets:Checking  -12.50 USD
          Expenses:Food     12.50 USD
        ''',
        dedent=True,
    )
    assert not errors
    balances, _index = balance_by_account(entries)
    assert balances['Assets:Checking'].get_currency_units('USD') == Amount(
        Decimal('-12.50'), 'USD',
    )
    assert balances['Expenses:Food'].get_currency_units('USD') == Amount(
        Decimal('12.50'), 'USD',
    )
