import collections
import datetime
from collections.abc import Sequence
from decimal import Decimal
from typing import NamedTuple

from ..types import Directive, LedgerError, Meta, Options, Price

__plugins__ = ('validate_unique_prices',)


class UniquePricesError(NamedTuple):
    source: Meta
    message: str
    entry: list[Price]


def validate_unique_prices(
    entries: Sequence[Directive],
    _options_map: Options,
) -> tuple[list[Directive], list[LedgerError]]:
    prices: dict[tuple[datetime.date, str, str], list[Price]] = collections.defaultdict(
        list,
    )
    for entry in entries:
        if not isinstance(entry, Price):
            continue
        key = (entry.date, entry.currency, entry.amount.currency)
        prices[key].append(entry)

    errors: list[LedgerError] = []
    for price_entries in prices.values():
        if len(price_entries) > 1:
            number_map: dict[Decimal, Price] = {
                pe.amount.number: pe for pe in price_entries
            }
            if len(number_map) > 1:
                error_entry = next(iter(number_map.values()))
                errors.append(
                    UniquePricesError(
                        error_entry.meta,
                        'Disagreeing price entries',
                        price_entries,
                    ),
                )

    return list(entries), errors
