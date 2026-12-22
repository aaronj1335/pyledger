from collections.abc import Sequence
from typing import NamedTuple

from .. import account as account_mod
from .. import interpolate
from .. import options as options_mod
from ..inventory import Inventory, get_weight
from ..number import ZERO
from ..types import (
    Directive,
    LedgerError,
    Meta,
    Options,
    Transaction,
    amount_mul,
)

__plugins__ = ('validate_sell_gains',)

EXTRA_TOLERANCE_MULTIPLIER = 2


class SellGainsError(NamedTuple):
    source: Meta
    message: str
    entry: Directive | None


def validate_sell_gains(
    entries: Sequence[Directive],
    options_map: Options,
) -> tuple[list[Directive], list[LedgerError]]:
    errors: list[LedgerError] = []
    acc_types = options_mod.get_account_types(options_map)
    proceed_types = {
        acc_types.assets,
        acc_types.liabilities,
        acc_types.equity,
        acc_types.expenses,
    }

    for entry in entries:
        if not isinstance(entry, Transaction):
            continue

        postings_at_cost = [p for p in entry.postings if p.cost is not None]
        if not postings_at_cost or not all(
            p.price is not None for p in postings_at_cost
        ):
            continue

        total_price = Inventory()
        total_proceeds = Inventory()
        for posting in entry.postings:
            if posting.cost is not None:
                if posting.price is None:
                    raise ValueError('Expected price on costed posting')
                total_price.add_amount(
                    amount_mul(posting.price, -posting.units.number),
                )
            else:
                atype = account_mod.get_account_type(posting.account)
                if atype in proceed_types:
                    total_proceeds.add_amount(get_weight(posting))

        dict_price = {pos.units.currency: pos.units.number for pos in total_price}
        dict_proceeds = {pos.units.currency: pos.units.number for pos in total_proceeds}

        tolerances = interpolate.infer_tolerances(entry.postings, options_map)
        invalid = False
        for currency, price_number in dict_price.items():
            tolerance = tolerances.get(currency) * EXTRA_TOLERANCE_MULTIPLIER
            proceeds_number = dict_proceeds.pop(currency, ZERO)
            if abs(price_number - proceeds_number) > tolerance:
                invalid = True
                break

        if invalid or dict_proceeds:
            diff_inv = total_price + (-total_proceeds)
            errors.append(
                SellGainsError(
                    entry.meta,
                    f'Invalid price vs. proceeds/gains: {total_price} vs. '
                    f'{total_proceeds}; difference: {diff_inv}',
                    entry,
                ),
            )

    return list(entries), errors
