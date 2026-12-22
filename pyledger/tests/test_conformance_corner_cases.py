import tempfile
from pathlib import Path

from ._conformance import (
    assert_bean_check_conformance,
    assert_bean_check_file_conformance,
)


def test_corner_lexer_single_letter_currency_flex_quirks() -> None:
    assert_bean_check_conformance(
        '2024-01-01 open Assets:Short V\n',
        expect_valid=True,
        dedent=False,
    )
    assert_bean_check_conformance(
        '2024-01-01 open Assets:Short V ',
        expect_valid=True,
        dedent=False,
    )
    assert_bean_check_conformance(
        '2024-01-01 open Assets:Short V',
        expect_valid=False,
        dedent=False,
    )
    assert_bean_check_conformance(
        '2024-01-01 open Assets:Short V,USD\n',
        expect_valid=False,
        dedent=False,
    )
    assert_bean_check_conformance(
        '2024-01-01 open Assets:Short V;comment\n',
        expect_valid=False,
        dedent=False,
    )
    assert_bean_check_conformance(
        '2024-01-01 open Assets:A\n'
        '2024-01-01 open Assets:B\n'
        '2024-01-02 * "x"\n'
        '  Assets:A  10 HOOL {1 V}\n'
        '  Assets:B -10 V\n',
        expect_valid=False,
        dedent=False,
    )
    assert_bean_check_conformance(
        '2024-01-01 open Assets:Short USD',
        expect_valid=True,
        dedent=False,
    )
    assert_bean_check_conformance(
        '2024-01-01 open Assets:Slash /V\n'
        '2024-01-01 open Assets:Under DJ_EURO\n'
        '2024-01-01 open Assets:Dot DJ.EURO\n'
        "2024-01-01 open Assets:Apos DJ'EURO\n"
        '2024-01-01 open Assets:Dash A-B1\n',
        expect_valid=True,
        dedent=False,
    )


def test_corner_lexer_invalid_tokens_and_invalid_dates() -> None:
    assert_bean_check_conformance(
        'Error:*:Token\n',
        expect_valid=False,
        dedent=False,
    )
    assert_bean_check_conformance(
        'Account:*:Bla\n',
        expect_valid=False,
        dedent=False,
    )
    assert_bean_check_conformance(
        '2013-05-40 * "Invalid date"\n'
        '  Expenses:Food   100 USD\n'
        '  Assets:Cash    -100 USD\n',
        expect_valid=False,
        dedent=False,
    )
    assert_bean_check_conformance(
        '2024-02-30 open Assets:Cash\n',
        expect_valid=False,
        dedent=False,
    )


def test_corner_parser_indent_and_blank_line_recovery() -> None:
    assert_bean_check_conformance(
        '2020-07-28 open Assets:Foo\n'
        '  2020-07-28 open Assets:Bar\n',
        expect_valid=False,
        strip_syntax_expecting=True,
        dedent=False,
    )
    assert_bean_check_conformance(
        '2020-07-28 open Assets:Foo\n'
        '\n'
        '  2020-07-28 open Assets:Bar\n',
        expect_valid=False,
        dedent=False,
    )
    assert_bean_check_conformance(
        '2014-04-20 * "Blank line inside transaction"\n'
        '  Assets:Checking   100 USD\n'
        '\n'
        '  Assets:Checking   -99 USD\n',
        expect_valid=False,
        dedent=False,
    )
    assert_bean_check_conformance(
        '2014-04-20 * "Blank line with spaces"\n'
        '  Assets:Checking   100 USD\n'
        '   \n'
        '  Assets:Checking   -99 USD\n',
        expect_valid=False,
        dedent=False,
    )


def test_corner_parser_error_recovery_drops_malformed_transactions() -> None:
    assert_bean_check_conformance(
        '''\
        2013-05-01 open Assets:Cash

        2013-05-02 * "Dinner"
          Expenses:Resta(urant              100 USD
          Assets:Cash                      -100 USD

        2013-05-03 balance Assets:Cash  -100 USD
        ''',
        expect_valid=False,
    )
    assert_bean_check_conformance(
        '''\
        2013-05-01 open Assets:Cash

        2013-05-02 * "Dinner" A:*:B
          Expenses:Food                     100 USD
          Assets:Cash                      -100 USD

        2013-05-03 balance Assets:Cash  -100 USD
        ''',
        expect_valid=False,
    )
    assert_bean_check_conformance(
        '''\
        2014-01-01 open Assets:Stock
        2014-01-01 open Assets:Cash
        2014-01-02 * "Leading comma in cost spec accepted by Bison grammar"
          Assets:Stock  10 HOOL {, USD}
          Assets:Cash  -100 USD
        2014-01-03 * "Leading comma in total cost spec accepted by Bison grammar"
          Assets:Stock  10 HOOL {{, USD}}
          Assets:Cash  -100 USD
        ''',
        expect_valid=True,
    )
    assert_bean_check_conformance(
        '''\
        2014-01-01 open Assets:Stock
        2014-01-01 open Assets:Cash
        2014-01-02 * "Bare comma in cost spec rejected"
          Assets:Stock  10 HOOL {,}
          Assets:Cash  -100 USD
        ''',
        expect_valid=False,
        strip_syntax_expecting=True,
    )
    assert_bean_check_conformance(
        '''\
        2014-01-01 open Assets:Stock
        2014-01-01 open Assets:Cash
        2014-01-02 * "Double comma in cost spec rejected"
          Assets:Stock  10 HOOL {100 USD, , 2014-01-01}
          Assets:Cash  -1000 USD
        ''',
        expect_valid=False,
        strip_syntax_expecting=True,
    )
    assert_bean_check_conformance(
        '''\
        2014-01-01 * "Slash in cost"
          Assets:Stock  10 HOOL {100 USD / 2014-01-01}
          Assets:Cash  -1000 USD
        ''',
        expect_valid=False,
        strip_syntax_expecting=True,
    )
    assert_bean_check_conformance(
        '2014-01-01 balance Assets:Cash  100 USD {1.00 USD}\n',
        expect_valid=False,
        strip_syntax_expecting=True,
        dedent=False,
    )
    assert_bean_check_conformance(
        '2014-01-01 * #tag ^link "String after tag"\n',
        expect_valid=False,
        strip_syntax_expecting=True,
        dedent=False,
    )


def test_corner_syntax_arithmetic_strings_narrations_and_pipe() -> None:
    assert_bean_check_conformance(
        '''\
        2024-01-01 open Assets:Cash
        2024-01-01 open Expenses:Misc

        2024-01-02 txn "Arithmetic"
          Expenses:Misc  (10 + 20) * 2 - 15 / 3 USD
          Assets:Cash   -(+55) USD

        2024-01-03 * "Escaped \\"quotes\\" and \\n newline"
          Expenses:Misc  10.00 USD
          Assets:Cash

        2024-01-04 * "Multi
        line
        narration"
          Expenses:Misc  5.00 USD
          Assets:Cash

        2024-01-05 *
          Expenses:Misc  1.00 USD
          Assets:Cash

        2024-01-06 * "Payee only" ""
          Expenses:Misc  2.00 USD
          Assets:Cash

        2024-01-07 * ""
          Expenses:Misc  3.00 USD
          Assets:Cash
        ''',
        expect_valid=True,
    )
    assert_bean_check_conformance(
        '''\
        2024-01-01 open Assets:Cash
        2024-01-01 open Expenses:Misc

        2024-01-02 * "Payee" | "Deprecated pipe"
          Expenses:Misc  10 USD
          Assets:Cash   -10 USD
        ''',
        expect_valid=False,
    )
    assert_bean_check_conformance(
        '''\
        option "allow_pipe_separator" "TRUE"
        2024-01-01 open Assets:Cash
        2024-01-01 open Expenses:Misc

        2024-01-02 * "Payee" | "Allowed pipe emits DeprecatedError"
          Expenses:Misc  10 USD
          Assets:Cash   -10 USD
        ''',
        expect_valid=False,
    )


def test_corner_pushtag_poptag_pushmeta_popmeta() -> None:
    assert_bean_check_conformance(
        '''\
        2024-01-01 open Assets:Cash
        2024-01-01 open Expenses:Food

        pushtag #outer
        pushmeta region: "west"
        pushmeta level: 1

        pushtag #inner
        pushmeta level: 2
        2024-01-02 * "Shadowed meta and nested tags"
          region: "override"
          Expenses:Food  10 USD
          Assets:Cash   -10 USD
        popmeta level:
        poptag #inner

        2024-01-03 * "Restored outer meta"
          Expenses:Food  20 USD
          Assets:Cash   -20 USD

        popmeta level:
        popmeta region:
        poptag #outer
        ''',
        expect_valid=True,
    )
    assert_bean_check_conformance(
        '''\
        2024-01-01 open Assets:Cash
        pushtag #unclosed
        ''',
        expect_valid=False,
    )
    assert_bean_check_conformance(
        '''\
        2024-01-01 open Assets:Cash
        poptag #never-pushed
        ''',
        expect_valid=False,
    )
    assert_bean_check_conformance(
        '''\
        2024-01-01 open Assets:Cash
        pushmeta forgotten: "yes"
        ''',
        expect_valid=False,
    )
    assert_bean_check_conformance(
        '''\
        2024-01-01 open Assets:Cash
        popmeta never-pushed:
        ''',
        expect_valid=False,
    )


def test_corner_all_seven_booking_methods() -> None:
    assert_bean_check_conformance(
        '''\
        2024-01-01 open Assets:Cash
        2024-01-01 open Income:Gains
        2024-01-01 open Assets:Strict HOOL "STRICT"
        2024-01-01 open Assets:StrictSize HOOL "STRICT_WITH_SIZE"
        2024-01-01 open Assets:Fifo HOOL "FIFO"
        2024-01-01 open Assets:Lifo HOOL "LIFO"
        2024-01-01 open Assets:Hifo HOOL "HIFO"
        2024-01-01 open Assets:None HOOL "NONE"

        2024-01-02 * "Seed STRICT"
          Assets:Strict  3 HOOL {100 USD}
          Assets:Strict  7 HOOL {120 USD}
          Assets:Cash

        2024-01-03 * "STRICT exact total match"
          Assets:Strict -10 HOOL {}
          Assets:Cash   1200 USD
          Income:Gains

        2024-01-02 * "Seed STRICT_WITH_SIZE"
          Assets:StrictSize  3 HOOL {100 USD}
          Assets:StrictSize  7 HOOL {120 USD}
          Assets:Cash

        2024-01-04 * "STRICT_WITH_SIZE exact lot size match"
          Assets:StrictSize  -3 HOOL {}
          Assets:Cash       350 USD
          Income:Gains

        2024-01-02 * "Seed FIFO"
          Assets:Fifo  5 HOOL {100 USD, 2024-01-01}
          Assets:Fifo  5 HOOL {150 USD, 2024-01-02}
          Assets:Cash

        2024-01-05 * "Sell FIFO"
          Assets:Fifo  -6 HOOL {}
          Assets:Cash  900 USD
          Income:Gains

        2024-01-02 * "Seed LIFO"
          Assets:Lifo  5 HOOL {100 USD, 2024-01-01}
          Assets:Lifo  5 HOOL {150 USD, 2024-01-02}
          Assets:Cash

        2024-01-06 * "Sell LIFO"
          Assets:Lifo  -6 HOOL {}
          Assets:Cash  900 USD
          Income:Gains

        2024-01-02 * "Seed HIFO"
          Assets:Hifo  5 HOOL {100 USD, 2024-01-01}
          Assets:Hifo  5 HOOL {150 USD, 2024-01-02}
          Assets:Cash

        2024-01-07 * "Sell HIFO"
          Assets:Hifo  -6 HOOL {}
          Assets:Cash  900 USD
          Income:Gains

        2024-01-02 * "Seed NONE"
          Assets:None  5 HOOL {100 USD}
          Assets:Cash

        2024-01-08 * "Sell NONE without matching lot"
          Assets:None  -5 HOOL {200 USD}
          Assets:Cash
        ''',
        expect_valid=True,
    )
    assert_bean_check_conformance(
        '''\
        2024-01-01 open Assets:Avg HOOL "AVERAGE"
        2024-01-01 open Assets:Cash

        2024-01-02 * "Buy 1"
          Assets:Avg  5 HOOL {100 USD}
          Assets:Cash

        2024-01-03 * "Buy 2"
          Assets:Avg  5 HOOL {120 USD}
          Assets:Cash

        2024-01-04 * "Sell AVERAGE unsupported"
          Assets:Avg  -4 HOOL {}
          Assets:Cash
        ''',
        expect_valid=False,
    )


def test_corner_incomplete_inputs_costs_prices_and_totals() -> None:
    assert_bean_check_conformance(
        '''\
        2010-05-01 open Assets:Account1
        2010-05-01 open Assets:Account2

        2010-05-28 * "Missing units number with cost preserves date=None"
          Assets:Account1            HOOL {300.00 USD}
          Assets:Account2    -600.00 USD
        ''',
        expect_valid=True,
    )
    assert_bean_check_conformance(
        '''\
        2010-05-01 open Assets:Account1
        2010-05-01 open Assets:Account2

        2010-05-28 * "Missing units with cost cannot resolve currency"
          Assets:Account1     {300.00 USD}
          Assets:Account2    -600.00 USD
        ''',
        expect_valid=False,
    )
    assert_bean_check_conformance(
        '''\
        2010-05-01 open Assets:Account1
        2010-05-01 open Assets:Account2

        2010-05-28 * "Missing units with price cannot resolve currency"
          Assets:Account2                @ 1.2 USD
          Assets:Account1     100.00 USD @
        ''',
        expect_valid=False,
    )
    assert_bean_check_conformance(
        '''\
        2024-01-01 open Assets:Stock
        2024-01-01 open Assets:Cash

        2024-01-02 * "Compound per-unit and total cost"
          Assets:Stock  10 HOOL {100.00 # 9.95 USD, "lot-a"}
          Assets:Cash  -1009.95 USD

        2024-01-03 * "Infer per-unit cost"
          Assets:Stock  10 HOOL {# 5.00 USD}
          Assets:Cash  -1005.00 USD

        2024-01-04 * "Infer total cost"
          Assets:Stock  10 HOOL {100.00 # USD}
          Assets:Cash  -1005.00 USD

        2024-01-05 * "Infer unit price"
          Assets:Cash   -100.00 USD
          Assets:Stock   80.00 EUR @ USD

        2024-01-06 * "Total price @@"
          Assets:Cash   -110.00 USD
          Assets:Stock   100.00 EUR @@ 110.00 USD

        2024-01-07 * "Zero price allowed"
          Assets:Stock    5.00 EUR @ 0 USD
          Assets:Cash     0.00 USD
        ''',
        expect_valid=True,
    )
    assert_bean_check_conformance(
        '''\
        2024-01-01 open Assets:Stock
        2024-01-01 open Assets:Cash

        2024-01-02 * "Negative price error"
          Assets:Stock   10 EUR @ -1.20 USD
          Assets:Cash    12 USD
        ''',
        expect_valid=False,
    )
    assert_bean_check_conformance(
        '''\
        2024-01-01 open Assets:Stock
        2024-01-01 open Assets:Cash

        2024-01-02 * "Zero units with cost error"
          Assets:Stock   0 HOOL {100 USD}
          Assets:Cash    0 USD
        ''',
        expect_valid=False,
    )
    assert_bean_check_conformance(
        '''\
        2024-01-01 open Assets:Stock
        2024-01-01 open Assets:Cash

        2024-01-02 * "Buy"
          Assets:Stock  10 HOOL {150.00 USD}
          Assets:Cash  -1500.00 USD

        2024-01-03 * "No matching lot prints Posting(...)"
          Assets:Stock  -5 HOOL {200.00 USD}
          Assets:Cash
        ''',
        expect_valid=False,
    )


def test_corner_tolerances_integer_default_and_account_rounding() -> None:
    assert_bean_check_conformance(
        '''\
        plugin "beancount.plugins.auto_accounts"
        option "inferred_tolerance_default" "*:0.005"

        1997-03-06 * "Integer CAD does not override wildcard default tolerance"
          Assets:Fund       7.9599 FND {125.63 CAD}
          Assets:Cash       -1000 CAD
        ''',
        expect_valid=True,
    )
    assert_bean_check_conformance(
        '''\
        option "infer_tolerance_from_cost" "TRUE"

        2024-01-01 open Assets:Fund
        2024-01-01 open Assets:Cash

        2024-01-02 * "Cost-derived tolerance expands USD bound"
          Assets:Fund  18.572 FND {30.96 USD}
          Assets:Fund  18.572 FND {30.96 USD}
          Assets:Cash  -1150.00 USD
        ''',
        expect_valid=True,
    )
    assert_bean_check_conformance(
        '''\
        option "account_rounding" "Rounding"

        2024-01-01 open Assets:Fund
        2024-01-01 open Assets:Cash
        2024-01-01 open Equity:Rounding

        2024-01-02 * "Rounding posting inserted"
          Assets:Fund   3.333 FND {10.00 USD}
          Assets:Cash  -33.33 USD
        ''',
        expect_valid=True,
    )


def test_corner_pad_and_balance_edge_cases() -> None:
    assert_bean_check_conformance(
        '''\
        2024-01-01 open Assets:Bank
        2024-01-01 open Assets:Bank:Checking
        2024-01-01 open Assets:Bank:Savings
        2024-01-01 open Equity:Opening

        2024-01-05 * "Multi-currency seed"
          Assets:Bank:Checking   1.00 USD
          Assets:Bank:Checking   1.00 CAD
          Assets:Bank:Checking   1.00 EUR
          Equity:Opening        -1.00 USD
          Equity:Opening        -1.00 CAD
          Equity:Opening        -1.00 EUR

        2024-01-10 pad Assets:Bank:Checking Equity:Opening

        2024-01-20 balance Assets:Bank:Checking  5.00 USD
        2024-01-20 balance Assets:Bank:Checking  3.00 CAD
        2024-01-20 balance Assets:Bank:Checking  1.00 EUR

        2024-01-25 * "Savings deposit"
          Assets:Bank:Savings   10.00 USD
          Equity:Opening       -10.00 USD

        2024-01-26 balance Assets:Bank  15.00 USD
        2024-01-27 balance Assets:Bank  15.05 ~ 0.10 USD
        ''',
        expect_valid=True,
    )
    assert_bean_check_conformance(
        '''\
        2024-01-01 open Assets:Cash
        2024-01-01 open Equity:Opening

        2024-01-02 pad Assets:Cash Equity:Opening
        2024-01-03 pad Assets:Cash Equity:Opening
        2024-01-05 balance Assets:Cash 100.00 USD
        ''',
        expect_valid=False,
    )
    assert_bean_check_conformance(
        '''\
        2024-01-01 open Assets:Stock
        2024-01-01 open Equity:Opening

        2024-01-02 * "Buy at cost"
          Assets:Stock   10 HOOL {100 USD}
          Equity:Opening

        2024-01-03 pad Assets:Stock Equity:Opening
        2024-01-04 balance Assets:Stock  15 HOOL
        ''',
        expect_valid=False,
    )
    assert_bean_check_conformance(
        '''\
        2024-01-01 open Assets:Cash
        2024-01-02 balance Assets:Cash  0.00 USD
        2024-01-02 balance Assets:Cash  1.00 USD
        ''',
        expect_valid=False,
    )


def test_corner_open_close_lifecycle_and_after_close_directives() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        base = Path(tmpdir)
        doc = base / 'closed_note.pdf'
        doc.write_text('pdf')
        ledger = base / 'lifecycle.beancount'
        ledger.write_text(
            '2024-01-01 open Assets:Cash USD\n'
            '2024-01-01 open Equity:Opening USD\n'
            '2024-01-02 * "Fund"\n'
            '  Assets:Cash     100.00 USD\n'
            '  Equity:Opening -100.00 USD\n'
            '2024-01-03 * "Drain"\n'
            '  Assets:Cash    -100.00 USD\n'
            '  Equity:Opening  100.00 USD\n'
            '2024-01-04 close Assets:Cash\n'
            '2024-01-05 balance Assets:Cash  0.00 USD\n'
            '2024-01-06 note Assets:Cash "Final statement archived"\n'
            '2024-01-07 document Assets:Cash "closed_note.pdf"\n',
        )
        assert_bean_check_file_conformance(ledger, expect_valid=True)

    assert_bean_check_conformance(
        '''\
        2024-01-05 open Assets:Cash
        2024-01-01 open Equity:Opening
        2024-01-02 * "Used before open"
          Assets:Cash     10 USD
          Equity:Opening -10 USD
        ''',
        expect_valid=False,
    )
    assert_bean_check_conformance(
        '''\
        2024-01-01 open Assets:Cash
        2024-01-01 open Equity:Opening
        2024-01-05 close Assets:Cash
        2024-01-06 * "Used after close"
          Assets:Cash     10 USD
          Equity:Opening -10 USD
        ''',
        expect_valid=False,
    )


def test_corner_includes_documents_and_options_errors() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        base = Path(tmpdir)
        sub = base / 'sub.beancount'
        sub.write_text('2024-01-01 open Assets:Cash\n')
        dup = base / 'dup.beancount'
        dup.write_text('include "sub.beancount"\ninclude "sub.beancount"\n')
        assert_bean_check_file_conformance(dup, expect_valid=False)

        cyc_a = base / 'a.beancount'
        cyc_b = base / 'b.beancount'
        cyc_a.write_text('include "b.beancount"\n2024-01-01 open Assets:A\n')
        cyc_b.write_text('include "a.beancount"\n2024-01-01 open Assets:B\n')
        assert_bean_check_file_conformance(cyc_a, expect_valid=False)

        missing_glob = base / 'missing_glob.beancount'
        missing_glob.write_text('include "does_not_match/*.beancount"\n')
        assert_bean_check_file_conformance(missing_glob, expect_valid=False)

        missing_doc = base / 'missing_doc.beancount'
        missing_doc.write_text(
            '2024-01-01 open Assets:Cash\n'
            '2024-01-02 document Assets:Cash "no_such_file.pdf"\n',
        )
        assert_bean_check_file_conformance(missing_doc, expect_valid=False)

    assert_bean_check_conformance(
        '''\
        option "invalid_option_name" "value"
        option "filename" "override.beancount"
        2024-01-01 open Assets:Cash
        ''',
        expect_valid=False,
    )
    assert_bean_check_conformance(
        '''\
        option "plugin_processing_mode" "raw"
        2024-01-01 open Assets:Cash
        2024-01-02 balance Assets:Cash  999 USD
        ''',
        expect_valid=True,
    )


def test_corner_builtin_plugins_core_six() -> None:
    assert_bean_check_conformance(
        '''\
        plugin "beancount.plugins.auto"
        2024-01-02 * "Auto opens everything"
          Expenses:Food  10.00 USD
          Assets:Cash
        ''',
        expect_valid=True,
    )
    assert_bean_check_conformance(
        '''\
        plugin "beancount.plugins.auto_accounts"
        2024-01-02 * "Auto accounts"
          Expenses:Food  10.00 USD
          Assets:Cash
        ''',
        expect_valid=True,
    )
    assert_bean_check_conformance(
        '''\
        plugin "beancount.plugins.leafonly"
        2024-01-01 open Assets:Bank
        2024-01-01 open Assets:Bank:Checking
        2024-01-01 open Equity:Opening
        2024-01-02 * "Posting to non-leaf"
          Assets:Bank     10 USD
          Equity:Opening -10 USD
        ''',
        expect_valid=False,
    )
    assert_bean_check_conformance(
        '''\
        plugin "beancount.plugins.onecommodity"
        2024-01-01 open Expenses:Food
        2024-01-01 open Assets:Cash
        2024-01-02 * "USD meal"
          Expenses:Food  10 USD
          Assets:Cash   -10 USD
        2024-01-03 * "CAD meal"
          Expenses:Food  10 CAD
          Assets:Cash   -10 CAD
        ''',
        expect_valid=False,
        unordered_errors=True,
        normalize_set_currencies=True,
    )
    assert_bean_check_conformance(
        '''\
        plugin "beancount.plugins.unique_prices"
        2024-01-02 price HOOL 100.00 USD
        2024-01-02 price HOOL 101.00 USD
        ''',
        expect_valid=False,
    )


def test_corner_builtin_plugins_extended_twelve() -> None:
    assert_bean_check_conformance(
        '''\
        plugin "beancount.plugins.noduplicates"
        2024-01-01 open Assets:Cash
        2024-01-01 open Expenses:Food
        2024-01-02 * "Coffee"
          Expenses:Food   5 USD
          Assets:Cash    -5 USD
        2024-01-02 * "Coffee"
          Expenses:Food   5 USD
          Assets:Cash    -5 USD
        ''',
        expect_valid=False,
    )
    assert_bean_check_conformance(
        '''\
        plugin "beancount.plugins.coherent_cost"
        2024-01-01 open Assets:Stock
        2024-01-01 open Assets:Cash
        2024-01-02 * "With cost"
          Assets:Stock  10 HOOL {100 USD}
          Assets:Cash  -1000 USD
        2024-01-03 * "Without cost"
          Assets:Stock   1 HOOL
          Assets:Cash   -1 HOOL
        ''',
        expect_valid=False,
    )
    assert_bean_check_conformance(
        '''\
        plugin "beancount.plugins.nounused"
        2024-01-01 open Assets:Used
        2024-01-01 open Assets:Unused
        2024-01-02 note Assets:Used "touched"
        ''',
        expect_valid=False,
    )
    assert_bean_check_conformance(
        '''\
        plugin "beancount.plugins.close_tree"
        2024-01-01 open Assets:Broker:A
        2024-01-01 open Assets:Broker:B
        2024-06-01 close Assets:Broker
        ''',
        expect_valid=True,
        unordered_entries=True,
    )
    assert_bean_check_conformance(
        '''\
        plugin "beancount.plugins.commodity_attr" "{'asset-class': ['stock', 'bond']}"
        2024-01-01 commodity FNDA
          asset-class: "stock"
        2024-01-01 commodity FNDB
          asset-class: "cash"
        2024-01-01 commodity FNDC
        ''',
        expect_valid=False,
        normalize_set_currencies=True,
    )
    assert_bean_check_conformance(
        '''\
        plugin "beancount.plugins.check_closing"
        2024-01-01 open Assets:Options
        2024-01-01 open Assets:Cash
        2024-01-02 * "Buy"
          Assets:Options  10 OPT {2.00 USD}
          Assets:Cash    -20.00 USD
        2024-01-03 * "Close partial fails"
          Assets:Options  -5 OPT {2.00 USD}
            closing: TRUE
          Assets:Cash     10.00 USD
        ''',
        expect_valid=False,
    )
    assert_bean_check_conformance(
        '''\
        plugin "beancount.plugins.check_drained"
        2024-01-01 open Assets:Temp USD
        2024-01-01 open Equity:Opening USD
        2024-01-02 * "Fund"
          Assets:Temp     50.00 USD
          Equity:Opening -50.00 USD
        2024-01-03 close Assets:Temp
        ''',
        expect_valid=False,
    )
    assert_bean_check_conformance(
        '''\
        plugin "beancount.plugins.check_average_cost"
        2024-01-01 open Assets:Fund "NONE"
        2024-01-01 open Assets:Cash
        2024-01-01 open Income:Gains
        2024-01-02 * "Buy 1"
          Assets:Fund  10 FND {100.00 USD}
          Assets:Cash -1000.00 USD
        2024-01-03 * "Buy 2"
          Assets:Fund  10 FND {120.00 USD}
          Assets:Cash -1200.00 USD
        2024-01-04 * "Sell far from average 110"
          Assets:Fund  -5 FND {100.00 USD}
          Assets:Cash  600.00 USD
          Income:Gains
        ''',
        expect_valid=False,
    )
    assert_bean_check_conformance(
        '''\
        plugin "beancount.plugins.sellgains"
        2024-01-01 open Assets:Stock
        2024-01-01 open Assets:Cash
        2024-01-01 open Income:Gains
        2024-01-02 * "Buy"
          Assets:Stock  10 HOOL {100.00 USD}
          Assets:Cash -1000.00 USD
        2024-01-03 * "Sell with mismatched proceeds vs price"
          Assets:Stock  -10 HOOL {100.00 USD} @ 120.00 USD
          Assets:Cash  1250.00 USD
          Income:Gains
        ''',
        expect_valid=False,
    )
    assert_bean_check_conformance(
        '''\
        plugin "beancount.plugins.check_commodity"
        2024-01-01 commodity USD
        2024-01-01 open Assets:Cash USD
        2024-01-01 open Assets:Euro EUR
        2024-01-02 * "Undeclared EUR"
          Assets:Euro   10 EUR
          Assets:Cash  -10 EUR
        ''',
        expect_valid=False,
    )
    assert_bean_check_conformance(
        '''\
        plugin "beancount.plugins.pedantic"
        2024-01-01 commodity USD
        2024-01-01 open Assets:Cash USD
        2024-01-01 open Expenses:Food USD
        2024-01-02 * "Clean pedantic ledger"
          Expenses:Food   10.00 USD
          Assets:Cash    -10.00 USD
        ''',
        expect_valid=True,
    )
