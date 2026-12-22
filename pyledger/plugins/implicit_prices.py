import collections
from collections.abc import Iterable
from decimal import Decimal

from ..inventory import Inventory, MatchResult
from ..types import (
    Amount,
    Directive,
    LedgerError,
    Options,
    Price,
    Transaction,
    new_metadata,
)

__plugins__ = ('add_implicit_prices',)

METADATA_FIELD = '__implicit_prices__'


def add_implicit_prices(
    entries: Iterable[Directive],
    _options_map: Options | None = None,
) -> tuple[list[Directive], list[LedgerError]]:
    new_entries: list[Directive] = []
    errors: list[LedgerError] = []
    new_price_entry_map: dict[tuple[object, str, Decimal, str], Price] = {}
    balances: dict[str, Inventory] = collections.defaultdict(Inventory)

    for entry in entries:
        new_entries.append(entry)
        if not isinstance(entry, Transaction):
            continue

        for posting in entry.postings:
            units = posting.units
            cost = posting.cost
            _, booking = balances[posting.account].add_position(posting)

            price_entry: Price | None = None
            if posting.price is not None:
                meta = new_metadata(entry.meta['filename'], entry.meta['lineno'])
                meta[METADATA_FIELD] = 'from_price'
                price_entry = Price(meta, entry.date, units.currency, posting.price)
            elif cost is not None and booking != MatchResult.REDUCED:
                meta = new_metadata(entry.meta['filename'], entry.meta['lineno'])
                meta[METADATA_FIELD] = 'from_cost'
                price_entry = Price(
                    meta,
                    entry.date,
                    units.currency,
                    Amount(cost.number, cost.currency),
                )

            if price_entry is not None:
                key = (
                    price_entry.date,
                    price_entry.currency,
                    price_entry.amount.number,
                    price_entry.amount.currency,
                )
                if key not in new_price_entry_map:
                    new_price_entry_map[key] = price_entry
                    new_entries.append(price_entry)

    return new_entries, errors
