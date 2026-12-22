import tempfile
from pathlib import Path

from ._conformance import (
    assert_bean_check_cli_matches_upstream,
    assert_bean_check_conformance,
    assert_bean_check_file_conformance,
)


def test_rustledger_issue_178_infer_posting_from_cost() -> None:
    assert_bean_check_conformance(
        '''\
        2026-01-01 open Equity:Opening-Balances USD
        2026-01-01 open Assets:Brokerage:Fund FNDX

        2026-01-01 * "Opening balance for brokerage fund"
          Assets:Brokerage:Fund  10 FNDX {100 USD}
          Equity:Opening-Balances
        ''',
        expect_valid=True,
    )


def test_rustledger_issue_179_indented_comments_in_metadata() -> None:
    assert_bean_check_conformance(
        '''\
        2022-02-14 commodity FNDX
          asset-class: "stock"
          ; Some comment helping remember what this commodity is.
          code: "1234"
          name: "TARGET RETIREMENT TRUST"

        2022-02-14 open Assets:Checking USD
          ; Comment inside open metadata
          bank-id: "001"
        2022-02-14 open Expenses:Food USD

        2022-02-15 * "Lunch"
          ; Comment before postings
          category: "dining"
          ; Comment between metadata and postings
          Expenses:Food    15.00 USD
            ; Comment inside posting metadata
            receipt: "r-01"
          ; Comment between postings
          Assets:Checking -15.00 USD
        ''',
        expect_valid=True,
    )


def test_rustledger_issue_180_no_ansi_escape_sequences_non_tty() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        ledger = Path(tmpdir) / 'invalid.beancount'
        ledger.write_text(
            '2026-01-01 open Equity:Opening-Balances USD\n'
            '2026-01-01 open Assets:Brokerage:Fund FNDX\n'
            '\n'
            '2026-01-01 * "Unbalanced opening"\n'
            '  Assets:Brokerage:Fund  10 FNDX {100 USD}\n'
            '  Equity:Opening-Balances       2000 USD\n',
        )
        proc = assert_bean_check_cli_matches_upstream(ledger, expect_valid=False)
        assert '\x1b' not in proc.stdout
        assert '\x1b' not in proc.stderr


def test_rustledger_issue_181_error_format_with_line_numbers_and_json() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        ledger = Path(tmpdir) / 'line_error.beancount'
        ledger.write_text(
            '2026-01-01 open Equity:Opening-Balances USD\n'
            '2026-01-01 open Assets:Brokerage:Fund FNDX\n'
            '\n'
            '2026-01-01 * "Opening balance"\n'
            '  Assets:Brokerage:Fund  10 FNDX {100 USD}\n'
            '  Equity:Opening-Balances       2000 USD\n',
        )
        proc = assert_bean_check_cli_matches_upstream(ledger, expect_valid=False)
        assert f'{ledger}:4: Transaction does not balance: (3000 USD)' in proc.stderr
        assert_bean_check_cli_matches_upstream(
            ledger, extra_args=('--json',), expect_valid=False,
        )


def test_rustledger_issue_202_directive_line_numbers_preserved() -> None:
    entries, errors = assert_bean_check_conformance(
        '''\
        2026-01-01 open Equity:Opening-Balances USD
        2026-01-01 open Assets:Brokerage:Fund FNDX

        2026-01-01 * "Opening balance"
          Assets:Brokerage:Fund  10 FNDX {100 USD}
          Equity:Opening-Balances       2000 USD
        ''',
        expect_valid=False,
    )
    assert [e.meta['lineno'] for e in entries] == [1, 2, 4]
    assert [e.source['lineno'] for e in errors] == [4]


def test_rustledger_issue_203_cost_without_currency_infers_currency() -> None:
    assert_bean_check_conformance(
        '''\
        2026-01-01 open Equity:Opening-Balances USD
        2026-01-01 open Assets:Brokerage:Fund FNDX

        2026-01-01 * "Opening balance"
          Assets:Brokerage:Fund  10 FNDX {100}
          Equity:Opening-Balances      -1000 USD
        ''',
        expect_valid=True,
    )


def test_rustledger_issue_207_balance_assertion_2x_tolerance() -> None:
    assert_bean_check_conformance(
        '''\
        2019-01-01 open Assets:Abc
        2019-01-01 open Expenses:Abc

        2020-01-01 * "Deposit"
          Assets:Abc    100.00 USD
          Expenses:Abc

        2020-01-02 balance Assets:Abc 100.01 USD
        ''',
        expect_valid=True,
    )
    assert_bean_check_conformance(
        '''\
        2019-01-01 open Assets:Abc
        2019-01-01 open Expenses:Abc

        2020-01-01 * "Deposit"
          Assets:Abc    100.00 USD
          Expenses:Abc

        2020-01-02 balance Assets:Abc 100.02 USD
        ''',
        expect_valid=False,
    )


def test_rustledger_issue_223_reverse_chronological_lot_matching() -> None:
    assert_bean_check_conformance(
        '''\
        2000-01-01 open Assets:Abc ABC
        2000-01-01 open Equity:Opening-Balances USD
        2000-01-01 open Expenses:Abc USD

        2026-01-02 * "Sale"
          Assets:Abc                                              -1 ABC {1 USD}
          Expenses:Abc

        2026-01-01 * "Opening balance"
          Assets:Abc                                 1 ABC {1 USD, 2026-01-01}
          Equity:Opening-Balances
        ''',
        expect_valid=True,
    )


def test_rustledger_issue_230_cost_without_currency_lot_matching_reverse() -> None:
    assert_bean_check_conformance(
        '''\
        2000-01-01 open Assets:Abc ABC
        2000-01-01 open Equity:Opening-Balances USD
        2000-01-01 open Expenses:Abc USD

        2026-01-02 * "Sale"
          Assets:Abc                                 -1 ABC {1 USD}
          Expenses:Abc

        2026-01-01 * "Opening balance"
          Assets:Abc                                  1 ABC {1}
          Equity:Opening-Balances -1 USD
        ''',
        expect_valid=True,
    )


def test_rustledger_issue_250_error_line_numbers_reverse_chronological() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        ledger = Path(tmpdir) / 'reverse_error.beancount'
        ledger.write_text(
            '2000-01-01 open Assets:Abc ABC\n'
            '2000-01-01 open Equity:Opening-Balances USD\n'
            '2000-01-01 open Expenses:Abc USD\n'
            '\n'
            '2026-01-02 * "Sale"\n'
            '  Assets:Abc                                -1 ABC {1 USD}\n'
            '  Expenses:Abc -2 USD\n'
            '\n'
            '2026-01-01 * "Opening balance"\n'
            '  Assets:Abc                                 1 ABC {1 USD}\n'
            '  Equity:Opening-Balances -1 USD\n',
        )
        proc = assert_bean_check_cli_matches_upstream(ledger, expect_valid=False)
        assert f'{ledger}:5: Transaction does not balance: (-3 USD)' in proc.stderr


def test_rustledger_issue_251_balance_tolerance_from_assertion_precision() -> None:
    assert_bean_check_conformance(
        '''\
        2026-01-01 open Assets:Abc ABC
        2026-01-01 open Expenses:Abc USD

        2026-01-01 * "Acquire"
          Assets:Abc               70.538 ABC {100 USD}
          Expenses:Abc

        2026-01-02 balance Assets:Abc                         70.53 ABC
        ''',
        expect_valid=True,
    )


def test_rustledger_issue_268_interpolated_amount_quantization_and_residual() -> None:
    assert_bean_check_conformance(
        '''\
        2025-01-01 open Assets:Abc ABC
        2025-01-01 open Assets:Cash
        2025-01-01 open Expenses:Abc
        2025-01-01 open Equity:Opening

        2026-01-03 balance Assets:Cash        0 USD

        2026-01-02 * "Purchase with rounding"
          Assets:Cash
          Assets:Abc                    12.3340 ABC {140.02 USD, 2025-01-01}
          Expenses:Abc                    -0.01 USD

        2026-01-01 * "Fund"
          Assets:Cash                   1727.00 USD
          Equity:Opening
        ''',
        expect_valid=True,
    )


def test_rustledger_issue_273_same_price_different_date_lots_reverse_chrono() -> None:
    assert_bean_check_conformance(
        '''\
        2025-01-01 open Assets:Abc ABC
        2025-01-01 open Assets:Cash
        2025-01-01 open Equity:Opening

        2026-01-04 balance Assets:Abc      0 ABC

        2026-01-03 * "Sell"
          Assets:Abc                      -2 ABC {10.01 USD, 2018-12-06}
          Assets:Abc                      -1 ABC {10.01 USD}
          Assets:Cash                  30.03 USD

        2026-01-01 * "Acquire"
          Assets:Abc                       2 ABC {10.01 USD, 2018-12-06}
          Assets:Abc                       1 ABC {10.01 USD}
          Equity:Opening
        ''',
        expect_valid=True,
    )


def test_rustledger_issue_274_integer_posting_with_fractional_cost() -> None:
    assert_bean_check_conformance(
        '''\
        2025-01-01 open Assets:Abc ABC
        2025-01-01 open Assets:Cash
        2025-01-01 open Expenses:FinancialServices

        2026-01-01 * "Purchase"
          Assets:Cash     -1049 USD
          Assets:Abc   104.8951 ABC {10 USD}
          Expenses:FinancialServices
        ''',
        expect_valid=True,
    )


def test_rustledger_issue_345_missing_plugin_preserves_error_line_numbers() -> None:
    import json
    import subprocess  # ruff: ignore[suspicious-subprocess-import]
    import sys

    from .. import loader as pl_loader
    from ..ops import validation as pl_validation

    with tempfile.TemporaryDirectory() as tmpdir:
        ledger = Path(tmpdir) / 'missing_plugin.beancount'
        ledger.write_text(
            'plugin "nonexistent.custom.plugin"\n'
            '\n'
            '2026-01-01 open Assets:Abc ABC\n'
            '2026-01-01 open Expenses:Abc USD\n'
            '\n'
            '2026-01-01 * "Acquire"\n'
            '  Assets:Abc               70.538 ABC {100 USD}\n'
            '  Expenses:Abc\n'
            '\n'
            '2026-01-02 balance Assets:Abc                         71.53 ABC\n',
        )
        _entries, errors, _options = pl_loader.load_file(
            ledger,
            extra_validations=pl_validation.HARDCORE_VALIDATIONS,
        )
        assert len(errors) == 2
        assert 'not a built-in plugin' in errors[0].message
        assert 'Traceback' not in errors[0].message
        assert errors[1].source is not None
        assert errors[1].source['lineno'] == 10

        proc = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
            [sys.executable, '-m', 'pyledger.check', str(ledger)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 1
        assert not proc.stdout
        assert 'Traceback' not in proc.stderr
        assert f'{ledger}:10: Balance failed for' in proc.stderr

        json_proc = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
            [sys.executable, '-m', 'pyledger.check', '--json', str(ledger)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert json_proc.returncode == 1
        assert not json_proc.stderr
        payload = json.loads(json_proc.stdout)
        assert len(payload['errors']) == 2
        assert payload['errors'][1]['lineno'] == 10


def test_rustledger_issue_276_multi_posting_fifo_lot_boundary_crossing() -> None:
    assert_bean_check_conformance(
        '''\
        option "operating_currency" "USD"

        2020-01-01 open Assets:Exchange  TOK,USD  "FIFO"
        2020-01-01 open Equity:Opening
        2020-01-01 open Income:Trading

        2021-01-01 * "Lot 1"
          Assets:Exchange   100 TOK {0.50 USD, 2021-01-01}
          Equity:Opening    -50 USD

        2022-05-19 * "Lot 2"
          Assets:Exchange   100 TOK {0.52 USD, 2022-05-19}
          Equity:Opening    -52 USD

        2022-05-20 * "Sell 50"
          Assets:Exchange   25 USD
          Assets:Exchange  -50 TOK {} @ 0.50 USD
          Income:Trading

        2022-05-22 * "Sell 80 across boundary"
          Assets:Exchange   -75 TOK {}
          Assets:Exchange    -5 TOK {}
          Assets:Exchange  40.60 USD
          Income:Trading

        2022-05-23 balance Assets:Exchange  70 TOK
        ''',
        expect_valid=True,
    )


def test_rustledger_issue_277_costspec_preserved_through_plugins() -> None:
    assert_bean_check_conformance(
        '''\
        option "operating_currency" "USD"
        plugin "beancount.plugins.auto_accounts"

        2020-01-01 open Assets:Stock  STK  "FIFO"
        2020-01-01 open Assets:Cash
        2020-01-01 open Income:CapitalGains

        2024-01-15 * "Buy"
          Assets:Stock   10 STK {150.00 USD, 2024-01-15}
          Assets:Cash   -1500 USD

        2024-06-15 * "Sell"
          Assets:Stock   -5 STK {}
          Assets:Cash    875 USD
          Income:CapitalGains

        2024-06-16 balance Assets:Stock  5 STK
        ''',
        expect_valid=True,
    )


def test_rustledger_issue_279_multi_posting_fifo_lot_exhaustion() -> None:
    assert_bean_check_conformance(
        '''\
        option "operating_currency" "USD"

        2020-01-01 open Assets:Exchange  TOK,USD  "FIFO"
        2020-01-01 open Equity:Opening
        2020-01-01 open Income:Trading

        2021-01-01 * "Lot 1"
          Assets:Exchange   350000 TOK {0.50 USD, 2021-01-01}
          Equity:Opening

        2022-05-19 * "Lot 2"
          Assets:Exchange   605489.04 TOK {0.5169 USD, 2022-05-19}
          Equity:Opening

        2022-05-20 * "Lot 3"
          Assets:Exchange   100000 TOK {0.517 USD, 2022-05-20}
          Assets:Exchange   -51700 USD

        2022-05-22 * "Sale 1"
          Assets:Exchange   -19000 TOK {}
          Assets:Exchange      -90.32 TOK {}
          Assets:Exchange   9545.16 USD
          Income:Trading

        2022-05-23 * "Sale 2"
          Assets:Exchange  -330909.68 TOK {}
          Assets:Exchange   165454.84 USD
          Income:Trading

        2022-05-24 balance Assets:Exchange  705489.04 TOK
        ''',
        expect_valid=True,
    )


def test_rustledger_issue_333_interpolated_precision_from_cost_spec() -> None:
    assert_bean_check_conformance(
        '''\
        2026-01-01 commodity CAD
        2026-01-01 commodity EQTY

        2026-01-01 open Assets:Cash-CAD CAD
        2026-01-01 open Assets:Stock-CAD:EQTY EQTY
        2026-01-01 open Equity:Opening CAD
        2026-01-01 open Expenses:Commission CAD

        2026-01-02 * "Opening balance"
          Assets:Cash-CAD           2801.02 CAD
          Equity:Opening

        2026-01-19 * "Buy stock"
          Assets:Stock-CAD:EQTY   1 EQTY { 2800.01 CAD }
          Expenses:Commission         1 CAD
          Assets:Cash-CAD
        ''',
        expect_valid=True,
    )


def test_rustledger_issue_365_include_glob_pattern() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        base = Path(tmpdir)
        inc_dir = base / 'sub'
        inc_dir.mkdir()
        (inc_dir / '01.beancount').write_text(
            '2024-02-01 * "Groceries"\n'
            '  Expenses:Food   50 USD\n'
            '  Assets:Bank    -50 USD\n',
        )
        (inc_dir / '02.beancount').write_text(
            '2024-03-01 * "Dinner"\n'
            '  Expenses:Food   30 USD\n'
            '  Assets:Bank    -30 USD\n',
        )
        main = base / 'main.beancount'
        main.write_text(
            'option "operating_currency" "USD"\n'
            '2024-01-01 open Assets:Bank USD\n'
            '2024-01-01 open Expenses:Food USD\n'
            '2024-01-01 open Equity:Opening USD\n'
            '2024-01-01 * "Opening"\n'
            '  Assets:Bank  1000 USD\n'
            '  Equity:Opening\n'
            'include "sub/*.beancount"\n'
            '2024-12-31 balance Assets:Bank 920 USD\n',
        )
        assert_bean_check_file_conformance(main, expect_valid=True)


def test_rustledger_issue_516_coherent_cost_with_cost_and_price() -> None:
    assert_bean_check_conformance(
        '''\
        option "operating_currency" "EUR"
        plugin "beancount.plugins.coherent_cost"

        2010-01-01 open Assets:Shares:XYZ
        2010-01-01 open Expenses:Financial
        2010-01-01 open Assets:Cash-EUR
        2010-01-01 open Income:Capital-Gains

        2014-11-14 txn "Buy 1"
          Assets:Shares:XYZ       18 XYZ {{745.92 EUR}}
          Expenses:Financial    4.00 EUR
          Assets:Cash-EUR    -749.92 EUR

        2016-04-20 txn "Buy 2"
          Assets:Shares:XYZ       16 XYZ {{737.76 EUR}}
          Expenses:Financial    4.00 EUR
          Assets:Cash-EUR    -741.76 EUR

        2018-03-21 * "Sell all"
          Assets:Shares:XYZ      -18 XYZ {41.44 EUR, 2014-11-14} @ 54.95 EUR
          Assets:Shares:XYZ      -16 XYZ {46.11 EUR, 2016-04-20} @ 54.95 EUR
          Income:Capital-Gains -384.62 EUR
          Expenses:Financial    4.00 EUR
          Assets:Cash-EUR    1864.30 EUR
        ''',
        expect_valid=True,
    )


def test_rustledger_issue_520_currency_accounts_auto_opens() -> None:
    assert_bean_check_conformance(
        '''\
        option "operating_currency" "EUR"
        plugin "beancount.plugins.currency_accounts" "Equity:Currency"

        2026-01-01 open Assets:Bank:EUR
        2026-01-01 open Assets:Bank:USD

        2026-03-17 * "Currency exchange"
          Assets:Bank:EUR       -100 EUR @ 1.10 USD
          Assets:Bank:USD        110 USD
        ''',
        expect_valid=True,
    )


def test_rustledger_issue_521_currency_accounts_cost_currency_weight() -> None:
    assert_bean_check_conformance(
        '''\
        option "operating_currency" "EUR"
        plugin "beancount.plugins.implicit_prices"
        plugin "beancount.plugins.close_tree"
        plugin "beancount.plugins.coherent_cost"
        plugin "beancount.plugins.currency_accounts" "Equity:Currency"

        2026-01-01 open Assets:Shares:RING
        2026-01-01 open Expenses:Financial
        2026-01-01 open Assets:Cash-USD

        2026-03-21 * "Buy RING" ""
          Assets:Shares:RING          9 RING {68.55 USD}
          Expenses:Financial          0.35205725 USD
          Assets:Cash-USD          -617.30205725 USD
        ''',
        expect_valid=True,
    )


def test_rustledger_issue_775_file_level_fifo_booking_method() -> None:
    assert_bean_check_conformance(
        '''\
        option "operating_currency" "USD"
        option "booking_method" "FIFO"

        2020-01-01 open Assets:Stock
        2020-01-01 open Assets:Cash       USD
        2020-01-01 open Expenses:Gains    USD

        2020-02-01 * "Buy lot 1"
          Assets:Stock    100 CORP {1 USD}
          Assets:Cash    -100 USD

        2020-03-01 * "Buy lot 2"
          Assets:Stock    100 CORP {2 USD}
          Assets:Cash    -200 USD

        2020-04-01 * "Buy lot 3"
          Assets:Stock    100 CORP {3 USD}
          Assets:Cash    -300 USD

        2020-05-01 * "Sell 50"
          Assets:Stock    -50 CORP {}
          Assets:Cash     100 USD
          Expenses:Gains
        ''',
        expect_valid=True,
    )


def test_rustledger_issue_1416_use_precise_interpolation_option() -> None:
    assert_bean_check_conformance(
        '''\
        option "use_precise_interpolation" "TRUE"

        2024-01-01 open Assets:Cash
        2024-01-01 open Expenses:A
        2024-01-01 open Expenses:B

        2024-01-02 * "Mixed precision"
          Assets:Cash  -10.00 USD
          Expenses:A     3.3333 USD
          Expenses:B
        ''',
        expect_valid=True,
    )


def test_rustledger_issue_1434_on_disk_document_for_unknown_account() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        base = Path(tmpdir)
        doc_dir = base / 'docs' / 'Assets' / 'Unopened'
        doc_dir.mkdir(parents=True)
        (doc_dir / '2024-01-05.statement.pdf').write_text('pdf')
        ledger = base / 'main.beancount'
        ledger.write_text(
            'option "documents" "docs"\n'
            '2024-01-01 open Assets:Cash\n',
        )
        assert_bean_check_file_conformance(ledger, expect_valid=True)


def test_rustledger_issue_2093_same_date_sell_before_buy_empty_cost() -> None:
    assert_bean_check_conformance(
        '''\
        2024-01-01 open Assets:Stock
        2024-01-01 open Assets:Cash

        2024-01-02 * "Sell listed before buy on same date"
          Assets:Stock -5 HOOL {}
          Assets:Cash

        2024-01-02 * "Buy listed second on same date"
          Assets:Stock 10 HOOL {100 USD}
          Assets:Cash -1000 USD
        ''',
        expect_valid=False,
    )


def test_rustledger_issue_2118_pool_identical_lots_fifo_lifo_order() -> None:
    assert_bean_check_conformance(
        '''\
        2024-01-01 open Assets:Stock "FIFO"
        2024-01-01 open Assets:Cash

        2024-01-02 * "Buy 1"
          Assets:Stock 5 HOOL {100 USD, 2024-01-01}
          Assets:Cash -500 USD

        2024-01-03 * "Buy 2"
          Assets:Stock 5 HOOL {110 USD, 2024-01-02}
          Assets:Cash -550 USD

        2024-01-04 * "Buy 3 pools into lot 1"
          Assets:Stock 5 HOOL {100 USD, 2024-01-01}
          Assets:Cash -500 USD

        2024-01-05 * "Sell 8 FIFO"
          Assets:Stock -8 HOOL {}
          Assets:Cash
        ''',
        expect_valid=True,
    )


def test_rustledger_issue_2325_total_cost_reduction_spanning_multiple_lots() -> None:
    assert_bean_check_conformance(
        '''\
        2024-01-01 open Assets:Stock "FIFO"
        2024-01-01 open Assets:Cash

        2024-01-02 * "Buy 1"
          Assets:Stock 10 HOOL {100 USD}
          Assets:Cash -1000 USD

        2024-01-03 * "Buy 2"
          Assets:Stock 10 HOOL {120 USD}
          Assets:Cash -1200 USD

        2024-01-04 * "Total cost reduction across lots"
          Assets:Stock -15 HOOL {{1600 USD}}
          Assets:Cash 1600 USD
        ''',
        expect_valid=False,
    )


def test_rustledger_issue_2329_merge_cost_star_leading_and_trailing() -> None:
    assert_bean_check_conformance(
        '''\
        2024-01-01 open Assets:Stock "FIFO"
        2024-01-01 open Assets:Cash

        2024-01-02 * "Buy 1"
          Assets:Stock 10 HOOL {100 USD}
          Assets:Cash -1000 USD

        2024-01-03 * "Buy 2 trailing star"
          Assets:Stock 10 HOOL {120 USD, *}
          Assets:Cash -1200 USD

        2024-01-04 * "Buy 3 leading star"
          Assets:Stock 10 HOOL {*, 130 USD}
          Assets:Cash -1300 USD
        ''',
        expect_valid=False,
    )


def test_rustledger_issue_2465_infer_currency_on_split_postings() -> None:
    assert_bean_check_conformance(
        '''\
        2024-01-01 open Assets:Cash
        2024-01-01 open Expenses:A
        2024-01-01 open Expenses:B

        2024-01-02 * "Split"
          Assets:Cash -100.00 USD
          Expenses:A 60.00
          Expenses:B 40.00
        ''',
        expect_valid=False,
    )


def test_rustledger_issue_2544_pushtag_applied_to_note_and_document() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        base = Path(tmpdir)
        doc = base / 'statement.pdf'
        doc.write_text('pdf')
        ledger = base / 'main.beancount'
        ledger.write_text(
            '2024-01-01 open Assets:Cash\n'
            'pushtag #t1\n'
            '2024-01-02 note Assets:Cash "Note text"\n'
            '2024-01-03 document Assets:Cash "statement.pdf"\n'
            'poptag #t1\n',
        )
        assert_bean_check_file_conformance(ledger, expect_valid=True)


def test_rustledger_issue_2545_duplicate_tags_deduplicated_as_set() -> None:
    assert_bean_check_conformance(
        '''\
        2024-01-01 open Assets:Cash
        2024-01-01 open Expenses:Food
        pushtag #dup
        pushtag #dup
        2024-01-02 * "Lunch" #dup #dup
          Assets:Cash -10 USD
          Expenses:Food 10 USD
        poptag #dup
        poptag #dup
        ''',
        expect_valid=True,
    )


def test_rustledger_issue_2571_cross_currency_sale_rejected() -> None:
    assert_bean_check_conformance(
        '''\
        2024-01-01 open Assets:Stock
        2024-01-01 open Assets:Cash
        2024-01-01 open Income:Gains

        2024-01-02 * "Buy"
          Assets:Stock 10 HOOL {100 USD}
          Assets:Cash -1000 USD

        2024-01-03 * "Sell in EUR"
          Assets:Stock -10 HOOL {100 USD}
          Assets:Cash 900 EUR
          Income:Gains
        ''',
        expect_valid=True,
    )


def test_rustledger_issue_2575_tag_after_first_posting_ignored() -> None:
    assert_bean_check_conformance(
        '''\
        2024-01-01 open Assets:Cash
        2024-01-01 open Expenses:Food

        2024-01-02 * "Tagged late"
          Assets:Cash -10 USD
          #late-tag
          Expenses:Food 10 USD
        ''',
        expect_valid=False,
    )


def test_rustledger_issue_2629_same_date_directive_sorting() -> None:
    assert_bean_check_conformance(
        '''\
        2024-01-02 close Assets:Temp
        2024-01-02 open Assets:Temp
        2024-01-01 open Assets:Cash
        2024-01-01 open Expenses:Food
        2024-01-02 commodity USD
        2024-01-02 * "First"
          Assets:Cash -10 USD
          Expenses:Food 10 USD
        2024-01-02 price USD 1.00 EUR
        2024-01-02 note Assets:Cash "hello"
        2024-01-02 query "q" "SELECT 1"
        2024-01-02 event "loc" "City"
        2024-01-02 custom "x" "y"
        2024-01-02 * "Second"
          Assets:Cash -5 USD
          Expenses:Food 5 USD
        2024-01-02 balance Assets:Cash 0 USD
        ''',
        expect_valid=True,
    )


def test_rustledger_issue_2635_symlink_include_resolution() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        base = Path(tmpdir)
        real_dir = base / 'real'
        link_dir = base / 'link'
        real_dir.mkdir()
        link_dir.mkdir()
        (real_dir / 'main.beancount').write_text(
            'include "sub.beancount"\n2024-01-01 open Assets:Real\n',
        )
        (real_dir / 'sub.beancount').write_text('2024-01-01 open Assets:FromReal\n')
        (link_dir / 'sub.beancount').write_text('2024-01-01 open Assets:FromLink\n')
        symlink = link_dir / 'main.beancount'
        symlink.symlink_to(real_dir / 'main.beancount')

        entries, _ = assert_bean_check_file_conformance(symlink, expect_valid=True)
        assert [e.account for e in entries] == ['Assets:FromLink', 'Assets:Real']


def test_rustledger_issue_2652_total_cost_per_unit_decimal_scale() -> None:
    assert_bean_check_conformance(
        '''\
        2024-01-01 open Assets:Stock
        2024-01-01 open Assets:Cash

        2024-01-02 * "Buy"
          Assets:Stock 10 HOOL {{25.00 USD}}
          Assets:Cash -25.00 USD
        ''',
        expect_valid=True,
    )


def test_rustledger_issue_3413_unitless_posting_with_price_from_inventory() -> None:
    assert_bean_check_conformance(
        '''\
        option "inferred_tolerance_default" "*:0.001"

        2024-01-01 open Assets:Cash        EUR
        2024-01-01 open Assets:Stock       HOOL
        2024-01-01 open Equity:Opening

        2024-01-01 commodity HOOL

        2024-01-02 * "Fund account"
          Assets:Cash        1000.00 EUR
          Equity:Opening

        2024-01-03 * "Buy"
          Assets:Stock       10 HOOL {50.00 USD}
          Assets:Cash           @ 1.25 USD
        ''',
        expect_valid=True,
    )


def test_rustledger_issue_3414_tolerance_multiplier_excludes_auto_posting() -> None:
    assert_bean_check_conformance(
        '''\
        option "inferred_tolerance_default" "*:0.001"
        option "tolerance_multiplier" "0.4"

        2024-01-01 open Assets:Cash
        2024-01-01 open Expenses:Travel

        2024-01-02 * "Hotel"
          Assets:Cash        -11.11 USD @ 3.75 EUR
          Expenses:Travel
        ''',
        expect_valid=True,
    )


def test_rustledger_issue_3452_unitless_price_division_28_digit_rounding() -> None:
    assert_bean_check_conformance(
        '''\
        option "inferred_tolerance_default" "*:0.001"

        2024-01-01 open Assets:Cash        EUR
        2024-01-01 open Assets:Stock       HOOL
        2024-01-01 open Equity:Opening

        2024-01-01 commodity HOOL

        2024-01-02 * "Fund account"
          Assets:Cash        10000.00 EUR
          Equity:Opening

        2024-01-03 * "Buy"
          Assets:Stock       11 HOOL {78.15 USD}
          Assets:Cash           @ (1 / 3.75) USD
        ''',
        expect_valid=True,
    )


def test_rustledger_issue_3460_tiny_residual_fixed_point_formatting() -> None:
    assert_bean_check_conformance(
        '''\
        2020-01-01 open Assets:A
        2020-01-01 open Assets:B

        2023-01-01 * "price"
          Assets:A 0.000000000000000001 BTC @ 0.00000000001 EUR
          Assets:B 0 EUR

        2023-01-02 * "cost"
          Assets:A 0.000000000000000001 BTC {0.00000000001 EUR}
          Assets:B 0 EUR

        2023-01-03 * "elided"
          Assets:A 0.000000000000000001 BTC @ 0.00000000001 EUR
          Assets:B

        2023-01-04 * "cancels"
          Assets:A  0.000000000000000001 BTC @ 0.00000000001 EUR
          Assets:A -0.000000000000000001 BTC @ 0.00000000001 EUR
          Assets:B 0 EUR
        ''',
        expect_valid=False,
    )
