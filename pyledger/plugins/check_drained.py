import collections
import datetime
from collections.abc import Sequence

from .. import account as account_mod
from .. import options as options_mod
from ..number import ZERO
from ..types import (
    Amount,
    Balance,
    Close,
    Directive,
    LedgerError,
    Open,
    Options,
    Transaction,
)

__plugins__ = ('check_drained',)

ONE_DAY = datetime.timedelta(days=1)


def check_drained(
    entries: Sequence[Directive],
    options_map: Options,
) -> tuple[list[Directive], list[LedgerError]]:
    acctypes = options_mod.get_account_types(options_map)
    new_entries: list[Directive] = []
    currencies: dict[str, set[str]] = collections.defaultdict(set)
    balances: dict[str, set[tuple[datetime.date, str]]] = collections.defaultdict(set)

    for entry in entries:
        if isinstance(entry, Transaction):
            for posting in entry.postings:
                if account_mod.is_balance_sheet_account(posting.account, acctypes):
                    currencies[posting.account].add(posting.units.currency)
        elif isinstance(entry, Open):
            if (
                account_mod.is_balance_sheet_account(entry.account, acctypes)
                and entry.currencies
            ):
                for currency in entry.currencies:
                    currencies[entry.account].add(currency)
        elif isinstance(entry, Balance) and account_mod.is_balance_sheet_account(
            entry.account, acctypes,
        ):
            balances[entry.account].add((entry.date, entry.amount.currency))

        if isinstance(entry, Close) and account_mod.is_balance_sheet_account(
            entry.account, acctypes,
        ):
            for currency in sorted(currencies[entry.account]):
                if (entry.date, currency) in balances[entry.account]:
                    continue
                new_entries.append(
                    Balance(
                        entry.meta,
                        entry.date + ONE_DAY,
                        entry.account,
                        Amount(ZERO, currency),
                        None,
                        None,
                    ),
                )

        new_entries.append(entry)

    return new_entries, []
