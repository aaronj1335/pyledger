from collections.abc import Sequence
from typing import NamedTuple

from ..types import Directive, LedgerError, Meta, Options, Transaction, filter_txns

__plugins__ = ('validate_coherent_cost',)


class CoherentCostError(NamedTuple):
    source: Meta
    message: str
    entry: Directive | None


def validate_coherent_cost(
    entries: Sequence[Directive],
    _options_map: Options,
) -> tuple[list[Directive], list[LedgerError]]:
    errors: list[LedgerError] = []
    with_cost: dict[str, Transaction] = {}
    without_cost: dict[str, Transaction] = {}
    for entry in filter_txns(entries):
        for posting in entry.postings:
            target = without_cost if posting.cost is None else with_cost
            target.setdefault(posting.units.currency, entry)

    for currency in sorted(set(with_cost) & set(without_cost)):
        errors.append(
            CoherentCostError(
                without_cost[currency].meta,
                f"Currency '{currency}' is used both with and without cost",
                with_cost[currency],
            ),
        )
    return list(entries), errors
