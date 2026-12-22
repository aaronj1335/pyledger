import collections
from collections.abc import Sequence

from .. import account as account_mod
from ..inventory import Inventory, get_cost
from ..types import (
    Directive,
    LedgerError,
    Open,
    Options,
    Posting,
    Transaction,
    new_metadata,
)

__plugins__ = ('insert_currency_trading_postings',)

META_PROCESSED = 'currency_accounts_processed'
DEFAULT_BASE_ACCOUNT = 'Equity:CurrencyAccounts'


def _group_postings_by_weight_currency(
    entry: Transaction,
) -> tuple[dict[str, list[Posting]], bool]:
    curmap: dict[str, list[Posting]] = collections.defaultdict(list)
    has_price = False
    for posting in entry.postings:
        currency = posting.units.currency
        if posting.cost is not None:
            currency = posting.cost.currency
            if posting.price is not None and posting.price.currency != currency:
                raise ValueError(
                    f'Price currency {posting.price.currency!r} does not match '
                    f'cost currency {currency!r}',
                )
        if posting.price is not None:
            has_price = True
        curmap[currency].append(posting)
    return curmap, has_price


def _get_neutralizing_postings(
    curmap: dict[str, list[Posting]],
    base_account: str,
    new_accounts: set[str],
) -> list[Posting]:
    new_postings: list[Posting] = []
    for currency, postings in curmap.items():
        inv = Inventory()
        for posting in postings:
            inv.add_amount(get_cost(posting))
        if inv.is_empty():
            new_postings.extend(postings)
            continue

        for pos in postings:
            cleaned = pos._replace(price=None) if pos.price is not None else pos
            new_postings.append(cleaned)

        only_pos = inv.get_only_position()
        if only_pos is None:
            raise RuntimeError(f'Expected single position for currency {currency!r}')
        acc = account_mod.join(base_account, currency)
        new_accounts.add(acc)
        new_postings.append(Posting(acc, -only_pos.units, None, None, None, None))

    return new_postings


def insert_currency_trading_postings(
    entries: Sequence[Directive],
    _options_map: Options,
    config: str = '',
) -> tuple[list[Directive], list[LedgerError]]:
    base_account = config.strip()
    if not account_mod.is_valid(base_account):
        base_account = DEFAULT_BASE_ACCOUNT

    errors: list[LedgerError] = []
    new_entries: list[Directive] = []
    new_accounts: set[str] = set()
    for entry in entries:
        out_entry: Directive = entry
        if isinstance(entry, Transaction):
            curmap, has_price = _group_postings_by_weight_currency(entry)
            if has_price and len(curmap) > 1:
                new_postings = _get_neutralizing_postings(
                    curmap, base_account, new_accounts,
                )
                meta = entry.meta.copy()
                meta[META_PROCESSED] = True
                out_entry = entry._replace(postings=new_postings, meta=meta)
        new_entries.append(out_entry)

    if not entries or not new_accounts:
        return new_entries, errors

    earliest_date = entries[0].date
    open_entries: list[Directive] = [
        Open(
            new_metadata('<currency_accounts>', index),
            earliest_date,
            acc,
            None,
            None,
        )
        for index, acc in enumerate(sorted(new_accounts))
    ]
    return open_entries + new_entries, errors
