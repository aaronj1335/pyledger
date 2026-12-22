import collections
from collections.abc import Sequence

from .. import account as account_mod
from ..flags import FLAG_PADDING
from ..inventory import Inventory
from ..types import (
    EMPTY_SET,
    Amount,
    Balance,
    Directive,
    LedgerError,
    Options,
    Pad,
    PadError,
    Position,
    Posting,
    Transaction,
    TxnPosting,
    amount_sub,
    posting_sortkey,
)
from . import balance as balance_ops

__plugins__ = ('pad',)


def _postings_by_account(
    entries: Sequence[Directive],
) -> dict[str, list[Directive | TxnPosting]]:
    by_account: dict[str, list[Directive | TxnPosting]] = collections.defaultdict(list)
    for entry in entries:
        if isinstance(entry, Transaction):
            for posting in entry.postings:
                by_account[posting.account].append(TxnPosting(entry, posting))
        elif isinstance(entry, (Pad, Balance)):
            by_account[entry.account].append(entry)
    return by_account


def pad(
    entries: Sequence[Directive],
    options_map: Options,
) -> tuple[list[Directive], list[LedgerError]]:
    pads = [entry for entry in entries if isinstance(entry, Pad)]
    if not pads:
        return entries if isinstance(entries, list) else list(entries), []

    pad_errors: list[LedgerError] = []
    pad_dict: dict[str, list[Pad]] = collections.defaultdict(list)
    for pad_entry in pads:
        pad_dict[pad_entry.account].append(pad_entry)

    by_account = _postings_by_account(entries)
    new_entries: dict[int, list[Transaction]] = {id(p): [] for p in pads}

    for account_name in sorted(pad_dict):
        active_pad: Pad | None = None
        is_child = account_mod.parent_matcher(account_name)
        postings: list[Directive | TxnPosting] = []
        for item_account, item_postings in by_account.items():
            if is_child(item_account):
                postings.extend(item_postings)
        postings.sort(key=posting_sortkey)

        padded_lots: set[str] = set()
        pad_balance = Inventory()

        for entry in postings:
            if isinstance(entry, TxnPosting):
                pad_balance.add_position(entry.posting)
            elif isinstance(entry, Pad):
                if entry.account == account_name:
                    active_pad = entry
                    padded_lots = set()
            elif isinstance(entry, Balance):
                check_amount = entry.amount
                balance_amount = pad_balance.get_currency_units(check_amount.currency)
                diff_amount = amount_sub(balance_amount, check_amount)
                tolerance = balance_ops.get_balance_tolerance(entry, options_map)

                if (
                    abs(diff_amount.number) > tolerance
                    and active_pad is not None
                    and check_amount.currency not in padded_lots
                ):
                    for pos in pad_balance.get_positions():
                        if (
                            pos.units.currency == check_amount.currency
                            and pos.cost is not None
                        ):
                            pad_errors.append(
                                PadError(
                                    entry.meta,
                                    'Attempt to pad an entry with cost for '
                                    f'balance: {pad_balance}',
                                    active_pad,
                                ),
                            )

                    diff_position = Position.from_amounts(
                        Amount(
                            check_amount.number - balance_amount.number,
                            check_amount.currency,
                        ),
                    )
                    narration = (
                        f'(Padding inserted for Balance of {check_amount} '
                        f'for difference {diff_position})'
                    )
                    neg_diff_position = -diff_position
                    txn_postings = [
                        Posting(
                            active_pad.account,
                            diff_position.units,
                            diff_position.cost,
                            None,
                            None,
                            entry.meta,
                        ),
                        Posting(
                            active_pad.source_account,
                            neg_diff_position.units,
                            neg_diff_position.cost,
                            None,
                            None,
                            entry.meta,
                        ),
                    ]
                    new_entry = Transaction(
                        active_pad.meta.copy(),
                        active_pad.date,
                        FLAG_PADDING,
                        None,
                        narration,
                        EMPTY_SET,
                        EMPTY_SET,
                        txn_postings,
                    )
                    new_entries[id(active_pad)].append(new_entry)
                    pos_out, _ = pad_balance.add_position(diff_position)
                    if pos_out is not None and pos_out.is_negative_at_cost():
                        raise ValueError(
                            f'Position held at cost goes negative: {pos_out}',
                        )
                padded_lots.add(check_amount.currency)

    padded_entries: list[Directive] = []
    for entry in entries:
        padded_entries.append(entry)
        if isinstance(entry, Pad):
            entry_list = new_entries[id(entry)]
            if entry_list:
                padded_entries.extend(entry_list)
            else:
                pad_errors.append(PadError(entry.meta, 'Unused Pad entry', entry))

    return padded_entries, pad_errors
