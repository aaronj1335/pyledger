import ast
import collections
from collections.abc import Sequence
from typing import NamedTuple

from ..inventory import Inventory
from ..number import ZERO, D
from ..types import (
    Booking,
    Directive,
    LedgerError,
    Meta,
    Options,
    Transaction,
    get_account_open_close,
)

__plugins__ = ('validate_average_cost',)

DEFAULT_TOLERANCE = 0.01


class MatchBasisError(NamedTuple):
    source: Meta
    message: str
    entry: Directive | None


def validate_average_cost(
    entries: Sequence[Directive],
    _options_map: Options,
    config_str: str | None = None,
) -> tuple[list[Directive], list[LedgerError]]:
    if config_str and config_str.strip():
        config_obj = ast.literal_eval(config_str)
        if not isinstance(config_obj, float):
            raise RuntimeError(
                'Invalid configuration for check_average_cost: must be a float',
            )
        tolerance = config_obj
    else:
        tolerance = DEFAULT_TOLERANCE

    min_tolerance = D(1 - tolerance)
    max_tolerance = D(1 + tolerance)

    errors: list[LedgerError] = []
    ocmap = get_account_open_close(entries)
    balances: dict[tuple[str, str, str | None], Inventory] = collections.defaultdict(
        Inventory,
    )
    for entry in entries:
        if not isinstance(entry, Transaction):
            continue
        for posting in entry.postings:
            dopen = ocmap.get(posting.account)
            if dopen and dopen[0] and dopen[0].booking == Booking.NONE:
                key = (
                    posting.account,
                    posting.units.currency,
                    posting.cost.currency if posting.cost is not None else None,
                )
                balance = balances[key]
                if posting.units.number < ZERO and posting.cost is not None:
                    average = balance.average().get_only_position()
                    if average is not None and average.cost is not None:
                        avg_num = average.cost.number
                        min_valid = avg_num * min_tolerance
                        max_valid = avg_num * max_tolerance
                        if not (min_valid <= posting.cost.number <= max_valid):
                            errors.append(
                                MatchBasisError(
                                    entry.meta,
                                    'Cost basis on reducing posting is too far from '
                                    f'the average cost ({posting.cost.number} '
                                    f'vs. {avg_num})',
                                    entry,
                                ),
                            )
                balance.add_position(posting)
    return list(entries), errors
