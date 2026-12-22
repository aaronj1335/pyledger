import tempfile
import time
from pathlib import Path

from .. import loader as pl_loader
from ._conformance import (
    assert_bean_check_cli_matches_upstream,
    assert_bean_check_conformance,
    normalize_entry,
)

_normalize_entry = normalize_entry


def test_conformance_valid_complex_ledger() -> None:
    assert_bean_check_conformance(
        '''\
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
        ''',
        expect_valid=True,
    )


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
        assert_bean_check_conformance(ledger_text, expect_valid=False)


def test_conformance_tolerances_conversions_and_custom_roots() -> None:
    assert_bean_check_conformance(
        '''\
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
        ''',
        expect_valid=True,
    )


def test_conformance_cli_end_to_end_modes() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        base = Path(tmpdir)
        valid = base / 'valid.beancount'
        valid.write_text(
            '2024-01-01 open Assets:Cash USD\n'
            '2024-01-01 open Expenses:Food USD\n'
            '2024-01-02 * "Lunch"\n'
            '  Expenses:Food  12.50 USD\n'
            '  Assets:Cash\n',
        )
        assert_bean_check_cli_matches_upstream(valid, expect_valid=True)
        assert_bean_check_cli_matches_upstream(
            valid, extra_args=('--json',), expect_valid=True,
        )

        needs_auto = base / 'auto.beancount'
        needs_auto.write_text(
            '2024-01-02 * "Lunch"\n'
            '  Expenses:Food  12.50 USD\n'
            '  Assets:Cash\n',
        )
        assert_bean_check_cli_matches_upstream(
            needs_auto, extra_args=('--auto',), expect_valid=True,
        )

        invalid = base / 'invalid.beancount'
        invalid.write_text(
            '2024-01-01 open Assets:Cash USD\n'
            '2024-01-01 open Expenses:Food USD\n'
            '2024-01-02 * "Bad"\n'
            '  Expenses:Food  12.50 USD\n'
            '  Assets:Cash   -10.00 USD\n'
            '2024-01-03 balance Assets:Cash  5.00 USD\n',
        )
        assert_bean_check_cli_matches_upstream(invalid, expect_valid=False)
        assert_bean_check_cli_matches_upstream(
            invalid, extra_args=('--json',), expect_valid=False,
        )

        assert_bean_check_cli_matches_upstream(
            base / 'does_not_exist.beancount', expect_valid=False,
        )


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
