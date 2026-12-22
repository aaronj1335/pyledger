import collections
import re
from collections.abc import Sequence
from typing import NamedTuple

from ..types import (
    Balance,
    Directive,
    LedgerError,
    Meta,
    Open,
    Options,
    Transaction,
)

__plugins__ = ('validate_one_commodity',)


class OneCommodityError(NamedTuple):
    source: Meta
    message: str
    entry: Directive | None


def validate_one_commodity(
    entries: Sequence[Directive],
    _options_map: Options,
    config: str | None = None,
) -> tuple[list[Directive], list[LedgerError]]:
    accounts_re = re.compile(config) if config else None
    units_map: dict[str, set[str]] = collections.defaultdict(set)
    cost_map: dict[str, set[str]] = collections.defaultdict(set)
    units_source_map: dict[str, Directive] = {}
    cost_source_map: dict[str, Directive] = {}

    skip_accounts: set[str] = set()
    for entry in entries:
        if not isinstance(entry, Open):
            continue
        if (
            not entry.meta.get('onecommodity', True)
            or (accounts_re is not None and not accounts_re.match(entry.account))
            or (entry.currencies and len(entry.currencies) > 1)
        ):
            skip_accounts.add(entry.account)

    for entry in entries:
        if isinstance(entry, Transaction):
            for posting in entry.postings:
                if posting.account in skip_accounts:
                    continue
                units_map[posting.account].add(posting.units.currency)
                if len(units_map[posting.account]) > 1:
                    units_source_map[posting.account] = entry
                if posting.cost is not None:
                    cost_map[posting.account].add(posting.cost.currency)
                    if len(cost_map[posting.account]) > 1:
                        cost_source_map[posting.account] = entry
        elif isinstance(entry, Balance):
            if entry.account in skip_accounts:
                continue
            units_map[entry.account].add(entry.amount.currency)
            if len(units_map[entry.account]) > 1:
                units_source_map[entry.account] = entry

    errors: list[LedgerError] = []
    for acct, currencies in units_map.items():
        if acct not in skip_accounts and len(currencies) > 1:
            joined = ','.join(sorted(currencies))
            errors.append(
                OneCommodityError(
                    units_source_map[acct].meta,
                    f"More than one currency in account '{acct}': {joined}",
                    None,
                ),
            )
    for acct, currencies in cost_map.items():
        if acct not in skip_accounts and len(currencies) > 1:
            joined = ','.join(sorted(currencies))
            errors.append(
                OneCommodityError(
                    cost_source_map[acct].meta,
                    f"More than one cost currency in account '{acct}': {joined}",
                    None,
                ),
            )

    return list(entries), errors
