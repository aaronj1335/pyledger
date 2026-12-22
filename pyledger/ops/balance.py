from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from ..number import ONE, ZERO
from ..types import (
    Amount,
    Balance,
    BalanceError,
    Close,
    Directive,
    LedgerError,
    Open,
    Options,
    Transaction,
    amount_sub,
)

__plugins__ = ('check',)


def get_balance_tolerance(
    balance_entry: Balance,
    options_map: Options,
) -> Decimal:
    if balance_entry.tolerance is not None:
        return balance_entry.tolerance
    expo = balance_entry.amount.number.as_tuple().exponent
    if isinstance(expo, int) and expo < 0:
        tolerance: Decimal = options_map['tolerance_multiplier'] * 2
        return ONE.scaleb(expo) * tolerance
    return ZERO


def check(
    entries: Sequence[Directive],
    options_map: Options,
) -> tuple[list[Directive], list[LedgerError]]:
    raw_entries: Sequence[Any] = entries
    bal_type = Balance
    asserted_accounts = {
        entry[2] for entry in raw_entries if type(entry) is bal_type
    }
    if not asserted_accounts:
        return entries if isinstance(entries, list) else list(entries), []

    open_type = Open
    close_type = Close
    open_map: dict[str, Open | None] = {}
    for entry in raw_entries:
        t = type(entry)
        if t is open_type:
            acct: str = entry[2]
            if acct in asserted_accounts:
                open_map[acct] = entry
        elif t is close_type:
            acct = entry[2]
            if acct in asserted_accounts:
                open_map.setdefault(acct, None)

    new_entries: list[Directive] = []
    check_errors: list[LedgerError] = []
    asserted_totals: dict[str, dict[str, Decimal]] = {
        acct: {} for acct in asserted_accounts
    }
    acct_targets: dict[str, tuple[dict[str, Decimal], ...]] = {}
    acct_targets_get = acct_targets.get
    new_append = new_entries.append
    zero = ZERO
    txn_type = Transaction

    for entry in raw_entries:
        t = type(entry)
        if t is txn_type:
            for posting in entry[7]:
                acct = posting[0]
                targets = acct_targets_get(acct)
                if targets is None:
                    tlist: list[dict[str, Decimal]] = []
                    if acct in asserted_accounts:
                        tlist.append(asserted_totals[acct])
                    idx = acct.find(':')
                    while idx != -1:
                        prefix = acct[:idx]
                        if prefix in asserted_accounts:
                            tlist.append(asserted_totals[prefix])
                        idx = acct.find(':', idx + 1)
                    targets = tuple(tlist)
                    acct_targets[acct] = targets
                if targets:
                    units = posting[1]
                    cur = units[1]
                    num = units[0]
                    for cur_map in targets:
                        prev = cur_map.get(cur)
                        cur_map[cur] = num if prev is None else prev + num
            new_append(entry)
            continue

        out_entry: Directive = entry
        if t is bal_type:
            bal: Any = entry
            bal_acct: str = bal.account
            expected_amount: Amount = bal.amount
            if bal_acct not in open_map:
                check_errors.append(
                    BalanceError(
                        bal.meta,
                        f"Invalid reference to unknown account '{bal_acct}'",
                        bal,
                    ),
                )
            else:
                open_entry = open_map[bal_acct]
                if (
                    open_entry is not None
                    and open_entry.currencies
                    and expected_amount.currency not in open_entry.currencies
                ):
                    check_errors.append(
                        BalanceError(
                            bal.meta,
                            f"Invalid currency '{expected_amount.currency}' "
                            'for Balance directive: ',
                            bal,
                        ),
                    )

            cur = expected_amount.currency
            accumulated = asserted_totals[bal_acct].get(cur, zero)
            balance_amount = Amount(accumulated, cur)
            diff_amount = amount_sub(balance_amount, expected_amount)
            tolerance = get_balance_tolerance(bal, options_map)

            if abs(diff_amount.number) > tolerance:
                direction = 'too much' if diff_amount.number > zero else 'too little'
                check_errors.append(
                    BalanceError(
                        bal.meta,
                        f"Balance failed for '{bal_acct}': expected "
                        f'{expected_amount} != accumulated {balance_amount} '
                        f'({abs(diff_amount.number)} {direction})',
                        bal,
                    ),
                )
                out_entry = bal._replace(
                    meta=bal.meta.copy(),
                    diff_amount=diff_amount,
                )

        new_append(out_entry)

    return new_entries, check_errors
