import collections
from collections.abc import Sequence
from decimal import Decimal

from .. import account as account_mod
from ..number import ONE, ZERO
from ..types import (
    Amount,
    Balance,
    BalanceError,
    Directive,
    LedgerError,
    Options,
    Transaction,
    amount_sub,
    get_account_open_close,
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
    asserted_accounts = {
        entry.account for entry in entries if isinstance(entry, Balance)
    }
    if not asserted_accounts:
        return list(entries), []

    new_entries: list[Directive] = []
    check_errors: list[LedgerError] = []

    parent_prefixes = tuple(f'{acct}:' for acct in asserted_accounts)
    open_close_map = get_account_open_close(entries)
    tracked_accounts: set[str] = set(asserted_accounts)
    for acct in open_close_map:
        if acct.startswith(parent_prefixes):
            tracked_accounts.add(acct)
    checked_unseen: dict[str, bool] = {}

    account_totals: dict[str, dict[str, Decimal]] = collections.defaultdict(
        lambda: collections.defaultdict(Decimal),
    )

    for entry in entries:
        if isinstance(entry, Transaction):
            for posting in entry.postings:
                acct = posting.account
                if acct in tracked_accounts:
                    account_totals[acct][posting.units.currency] += (
                        posting.units.number
                    )
                elif acct not in checked_unseen:
                    is_sub = acct.startswith(parent_prefixes)
                    checked_unseen[acct] = is_sub
                    if is_sub:
                        tracked_accounts.add(acct)
                        account_totals[acct][posting.units.currency] += (
                            posting.units.number
                        )
            new_entries.append(entry)
            continue

        out_entry: Directive = entry
        if isinstance(entry, Balance):
            expected_amount = entry.amount
            open_entry = None
            pair = open_close_map.get(entry.account)
            if pair is None:
                check_errors.append(
                    BalanceError(
                        entry.meta,
                        f"Invalid reference to unknown account '{entry.account}'",
                        entry,
                    ),
                )
            else:
                open_entry = pair[0]

            if (
                open_entry is not None
                and open_entry.currencies
                and expected_amount.currency not in open_entry.currencies
            ):
                check_errors.append(
                    BalanceError(
                        entry.meta,
                        f"Invalid currency '{expected_amount.currency}' "
                        'for Balance directive: ',
                        entry,
                    ),
                )

            cur = expected_amount.currency
            is_child = account_mod.parent_matcher(entry.account)
            accumulated = ZERO
            for acct, cur_map in account_totals.items():
                if is_child(acct):
                    accumulated += cur_map.get(cur, ZERO)

            balance_amount = Amount(accumulated, cur)
            diff_amount = amount_sub(balance_amount, expected_amount)
            tolerance = get_balance_tolerance(entry, options_map)

            if abs(diff_amount.number) > tolerance:
                direction = 'too much' if diff_amount.number > ZERO else 'too little'
                check_errors.append(
                    BalanceError(
                        entry.meta,
                        f"Balance failed for '{entry.account}': expected "
                        f'{expected_amount} != accumulated {balance_amount} '
                        f'({abs(diff_amount.number)} {direction})',
                        entry,
                    ),
                )
                out_entry = entry._replace(
                    meta=entry.meta.copy(),
                    diff_amount=diff_amount,
                )

        new_entries.append(out_entry)

    return new_entries, check_errors
