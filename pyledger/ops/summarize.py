import collections
import datetime
from collections.abc import Sequence

from ..inventory import Inventory
from ..types import (
    Account,
    Booking,
    Close,
    Directive,
    Open,
    Transaction,
    get_account_open_close,
)


def balance_by_account(
    entries: Sequence[Directive],
    date: datetime.date | None = None,
    compress_unbooked: bool = False,
) -> tuple[dict[Account, Inventory], int]:
    balances: dict[Account, Inventory] = collections.defaultdict(Inventory)
    index = len(entries)
    for i, entry in enumerate(entries):
        if date is not None and entry.date >= date:
            index = i
            break
        if isinstance(entry, Transaction):
            for posting in entry.postings:
                balances[posting.account].add_position(posting)

    if compress_unbooked:
        oc_map = get_account_open_close(entries)
        for acct, bal in list(balances.items()):
            pair = oc_map.get(acct)
            dopen = pair[0] if pair is not None else None
            if dopen is not None and dopen.booking is Booking.NONE:
                balances[acct] = Inventory(bal.average())

    return balances, index


def get_open_entries(
    entries: Sequence[Directive],
    date: datetime.date | None = None,
) -> list[Open]:
    open_entries: dict[Account, tuple[int, Open]] = {}
    for index, entry in enumerate(entries):
        if date is not None and entry.date >= date:
            break
        if isinstance(entry, Open):
            existing = open_entries.get(entry.account)
            if existing is None or entry.date < existing[1].date:
                open_entries[entry.account] = (index, entry)
        elif isinstance(entry, Close):
            open_entries.pop(entry.account, None)
    return [entry for _, entry in sorted(open_entries.values())]


def truncate(
    entries: Sequence[Directive],
    date: datetime.date,
) -> list[Directive]:
    return [entry for entry in entries if entry.date < date]
