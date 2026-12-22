import tempfile
from decimal import Decimal
from pathlib import Path

from ._conformance import (
    assert_bean_check_conformance,
    assert_bean_check_file_conformance,
)


def test_real_world_reverse_chronological_ledger_with_org_headers_and_tags() -> None:
    assert_bean_check_conformance(
        '''\
        option "title" "Synthetic Personal Ledger"
        option "operating_currency" "USD"

        * 2023

        ** 2023-03

        2023-03-15 balance Assets:Bank:Checking  1845.25 USD

        2023-03-10 * "Monthly utility payment" #bills #home ^inv-2023-03
          Expenses:Utilities:Electric     94.75 USD
          Assets:Bank:Checking           -94.75 USD

        ** 2023-02

        2023-02-20 * "Grocery run" #food #weekly
          Expenses:Food:Groceries         60.00 USD
          Assets:Bank:Checking           -60.00 USD

        2023-02-01 balance Assets:Bank:Checking  2000.00 USD

        ** 2023-01

        2023-01-05 * "Opening deposit" #init
          Assets:Bank:Checking          2000.00 USD
          Equity:Opening-Balances      -2000.00 USD

        * Accounts

        2022-01-01 open Assets:Bank:Checking USD
        2022-01-01 open Expenses:Utilities:Electric USD
        2022-01-01 open Expenses:Food:Groceries USD
        2022-01-01 open Equity:Opening-Balances USD
        ''',
        expect_valid=True,
    )


def test_real_world_multi_lot_fund_exchange_with_rounding_adjustment() -> None:
    assert_bean_check_conformance(
        '''\
        2020-01-01 open Assets:Retire:FundA FNDA
        2020-01-01 open Assets:Retire:FundB FNDB
        2020-01-01 open Assets:Bank:Main USD
        2020-01-01 open Expenses:Rounding USD

        2021-07-01 balance Assets:Retire:FundA  0 FNDA
        2021-07-01 balance Assets:Retire:FundB  250.4500 FNDB

        2021-06-15 * "Exchange FundA lots into FundB"
          Assets:Retire:FundB   250.4500 FNDB {12.845312 USD}
          Expenses:Rounding       -0.0583904 USD
          Assets:Retire:FundA   -10.1250 FNDA {118.40 USD, 2020-03-10}
          Assets:Retire:FundA   -16.2500 FNDA {124.20 USD, 2020-09-20}

        2020-09-20 * "Contribution 2"
          Assets:Retire:FundA    16.2500 FNDA {124.20 USD}
          Assets:Bank:Main      -2018.25 USD

        2020-03-10 * "Contribution 1"
          Assets:Retire:FundA    10.1250 FNDA {118.40 USD}
          Assets:Bank:Main      -1198.80 USD
        ''',
        expect_valid=True,
    )


def test_real_world_positive_acquisition_with_both_cost_and_price() -> None:
    assert_bean_check_conformance(
        '''\
        plugin "beancount.plugins.implicit_prices"

        2021-01-01 open Assets:Broker:Stock EQTY
        2021-01-01 open Assets:Broker:Cash USD
        2021-01-01 open Income:Compensation:Equity USD
        2021-01-01 open Expenses:Taxes:Withholding USD

        2021-04-01 * "Discounted stock purchase with market price"
          Assets:Broker:Stock          40.0000 EQTY {82.500000 USD} @ 110.00 USD
          Assets:Broker:Cash         -3300.00 USD

        2021-07-01 * "Multi-tranche allocation at same cost and market price"
          Assets:Broker:Stock           1.2500 EQTY {90.00 USD} @ 125.00 USD
          Assets:Broker:Stock           0.7500 EQTY {90.00 USD} @ 125.00 USD
          Assets:Broker:Stock           2.0000 EQTY {90.00 USD} @ 125.00 USD
          Assets:Broker:Cash          -360.00 USD

        2021-07-02 balance Assets:Broker:Stock  44.0000 EQTY
        ''',
        expect_valid=True,
    )


def test_real_world_many_lot_account_transfer_high_precision() -> None:
    lines = [
        '2019-01-01 open Assets:BrokerOld:Fund FNDA',
        '2019-01-01 open Assets:BrokerNew:Fund FNDA',
        '2019-01-01 open Equity:Opening USD',
        '2019-01-01 open Expenses:Rounding USD',
        '',
    ]
    lot_specs: list[tuple[str, Decimal, Decimal]] = []
    for idx in range(50):
        month = (idx % 12) + 1
        year = 2019 + (idx // 12)
        day = (idx % 25) + 1
        d_str = f'{year:04d}-{month:02d}-{day:02d}'
        units = Decimal('3.125000000001') + Decimal(idx) * Decimal('0.071234567891')
        cost = Decimal('41.12345678') + Decimal(idx) * Decimal('0.37123456')
        lot_specs.append((d_str, units, cost))

    transfer_lines = ['2024-02-01 * "In-kind transfer of 50 high-precision lots"']
    total_units = Decimal(0)
    for d_str, units, cost in lot_specs:
        total_units += units
        transfer_lines.extend((
            f'  Assets:BrokerOld:Fund  -{units} FNDA {{{cost} USD, {d_str}}}',
            f'  Assets:BrokerNew:Fund   {units} FNDA {{{cost} USD, {d_str}}}',
        ))
    lines.extend((
        '2024-02-02 balance Assets:BrokerOld:Fund  0 FNDA',
        f'2024-02-02 balance Assets:BrokerNew:Fund  {total_units} FNDA',
        '',
        '\n'.join(transfer_lines),
        '',
    ))

    for d_str, units, cost in reversed(lot_specs):
        lines.extend((
            f'{d_str} * "Periodic buy"',
            f'  Assets:BrokerOld:Fund  {units} FNDA {{{cost} USD}}',
            '  Equity:Opening',
            '',
        ))

    assert_bean_check_conformance('\n'.join(lines), expect_valid=True, dedent=False)


def test_real_world_near_tolerance_residuals_pass_and_fail() -> None:
    assert_bean_check_conformance(
        '''\
        2022-01-01 open Assets:Broker:Fund FNDA
        2022-01-01 open Assets:Broker:Cash USD
        2022-01-01 open Income:CapitalGains USD

        2022-01-10 * "Buy"
          Assets:Broker:Fund   20.123 FNDA {100.00 USD}
          Assets:Broker:Cash  -2012.30 USD

        2022-06-15 * "Sell with 0.0049 USD residual inside 0.005 tolerance"
          Assets:Broker:Cash   2414.76 USD
          Assets:Broker:Fund  -20.123 FNDA {100.00 USD, 2022-01-10} @ 120.00 USD
          Income:CapitalGains  -402.4551 USD
        ''',
        expect_valid=True,
    )
    assert_bean_check_conformance(
        '''\
        2022-01-01 open Assets:Broker:Fund FNDA
        2022-01-01 open Assets:Broker:Cash USD
        2022-01-01 open Income:CapitalGains USD

        2022-01-10 * "Buy"
          Assets:Broker:Fund   20.123 FNDA {100.00 USD}
          Assets:Broker:Cash  -2012.30 USD

        2022-06-15 * "Sell with 0.006 USD residual outside 0.005 tolerance"
          Assets:Broker:Cash   2414.76 USD
          Assets:Broker:Fund  -20.123 FNDA {100.00 USD, 2022-01-10} @ 120.00 USD
          Income:CapitalGains  -402.454 USD
        ''',
        expect_valid=False,
    )


def test_real_world_same_day_balance_transaction_and_close_reverse_chrono() -> None:
    assert_bean_check_conformance(
        '''\
        2022-08-31 close Assets:Bank:OldChecking
        2022-08-31 balance Assets:Bank:OldChecking  450.00 USD

        2022-08-31 * "Transfer remaining balance before closing"
          Assets:Bank:OldChecking  -450.00 USD
          Assets:Bank:NewChecking   450.00 USD

        2022-09-01 balance Assets:Bank:OldChecking  0.00 USD
        2022-09-01 balance Assets:Bank:NewChecking  450.00 USD

        2022-01-15 * "Initial funding"
          Assets:Bank:OldChecking   450.00 USD
          Equity:Opening           -450.00 USD

        2022-01-01 open Assets:Bank:OldChecking USD
        2022-01-01 open Assets:Bank:NewChecking USD
        2022-01-01 open Equity:Opening USD
        ''',
        expect_valid=True,
    )


def test_real_world_commodity_metadata_indented_comments_and_empty_values() -> None:
    assert_bean_check_conformance(
        '''\
        2019-01-01 commodity FNDA
          asset-class: "equity"
          ; Internal note about fund benchmark
          expense-ratio: "0.04%"
          ticker-group: "index-us"

        2019-01-01 open Assets:Bank:Checking USD
        2019-01-01 open Expenses:General USD

        2022-05-10 * "Expense with empty, numeric, and string metadata"
          flagged:
          receipt-num: 4021
          source-note: "paper-copy"
          ; Indented comment before posting
          Expenses:General    35.40 USD
            sub-note:
          Assets:Bank:Checking -35.40 USD
        ''',
        expect_valid=True,
    )


def test_real_world_multi_file_include_layout_with_prices_and_commodities() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        base = Path(tmpdir)
        (base / 'commodities.beancount').write_text(
            '2020-01-01 commodity USD\n'
            '  name: "US Dollar"\n'
            '2020-01-01 commodity FNDA\n'
            '  asset-class: "stock"\n'
            '  ; Remember index composition\n'
            '  name: "Synthetic Index Fund A"\n',
        )
        (base / 'prices.beancount').write_text(
            '* Prices\n'
            '2023-03-01 price FNDA 112.45 USD\n'
            '2023-02-01 price FNDA 108.10 USD\n'
            '2023-01-01 price FNDA 104.00 USD\n',
        )
        (base / 'archive.beancount').write_text(
            '2022-06-01 * "Earlier purchase"\n'
            '  Assets:Broker:Fund  10.000 FNDA {95.00 USD}\n'
            '  Assets:Bank:Cash   -950.00 USD\n',
        )
        main = base / 'main.beancount'
        main.write_text(
            'option "operating_currency" "USD"\n'
            'include "commodities.beancount"\n'
            'include "prices.beancount"\n'
            'include "archive.beancount"\n'
            '\n'
            '2020-01-01 open Assets:Broker:Fund FNDA\n'
            '2020-01-01 open Assets:Bank:Cash USD\n'
            '2020-01-01 open Equity:Opening USD\n'
            '2020-01-01 open Income:Gains USD\n'
            '\n'
            '2023-02-15 * "Partial sale"\n'
            '  Assets:Broker:Fund  -4.000 FNDA {95.00 USD, 2022-06-01} @ 110.00 USD\n'
            '  Assets:Bank:Cash    440.00 USD\n'
            '  Income:Gains\n'
            '\n'
            '2023-02-16 balance Assets:Broker:Fund  6.000 FNDA\n'
            '2020-01-02 * "Opening cash"\n'
            '  Assets:Bank:Cash   2000.00 USD\n'
            '  Equity:Opening    -2000.00 USD\n',
        )
        assert_bean_check_file_conformance(main, expect_valid=True)


def test_real_world_multi_currency_three_commodity_trade_with_links() -> None:
    assert_bean_check_conformance(
        '''\
        2021-01-01 open Assets:Broker:FundA FNDA
        2021-01-01 open Assets:Broker:FundB FNDB
        2021-01-01 open Assets:Broker:Cash USD
        2021-01-01 open Expenses:Fees USD
        2021-01-01 open Income:Gains USD

        2021-02-01 * "Buy FundA" ^rebal-1
          Assets:Broker:FundA   15.000 FNDA {50.00 USD}
          Assets:Broker:Cash  -750.00 USD

        2021-08-01 * "Swap FundA to FundB with commission" ^rebal-1
          Assets:Broker:FundA  -15.000 FNDA {50.00 USD, 2021-02-01} @ 60.00 USD
          Assets:Broker:FundB   12.000 FNDB {74.50 USD}
          Expenses:Fees           6.00 USD
          Income:Gains

        2021-08-02 balance Assets:Broker:FundA  0 FNDA
        2021-08-02 balance Assets:Broker:FundB  12.000 FNDB
        ''',
        expect_valid=True,
    )


def test_real_world_payroll_multi_currency_posting_group_order() -> None:
    assert_bean_check_conformance(
        '''\
        2023-01-01 open Assets:Bank:Checking USD
        2023-01-01 open Assets:Employer:Leave LVHR
        2023-01-01 open Assets:Retire:Limit LIMITUSD
        2023-01-01 open Expenses:Retire:Limit LIMITUSD
        2023-01-01 open Expenses:Taxes:Fed USD
        2023-01-01 open Income:Employer:Salary USD
        2023-01-01 open Income:Employer:Leave LVHR

        2023-01-15 * "Employer" "Biweekly payroll"
          Assets:Bank:Checking        2800.00 USD
          Assets:Retire:Limit         -500.00 LIMITUSD
          Expenses:Retire:Limit        500.00 LIMITUSD
          Expenses:Taxes:Fed          1200.00 USD
          Income:Employer:Salary     -4000.00 USD
          Assets:Employer:Leave          4.00 LVHR
          Income:Employer:Leave         -4.00 LVHR
        ''',
        expect_valid=True,
    )
