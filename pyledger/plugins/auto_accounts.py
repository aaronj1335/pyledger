from collections.abc import Sequence
from typing import Any

from ..types import (
    Directive,
    LedgerError,
    Open,
    Options,
    Transaction,
    entry_sortkey,
    new_metadata,
)

__plugins__ = ('auto_insert_open',)


def auto_insert_open(
    entries: Sequence[Directive],
    _options_map: Options,
) -> tuple[list[Directive], list[LedgerError]]:
    raw_entries: Sequence[Any] = entries
    open_type = Open
    txn_type = Transaction
    opened_accounts: set[str] = set()
    first_used: dict[str, Directive] = {}
    for entry in raw_entries:
        t = type(entry)
        if t is txn_type:
            edate = entry.date
            for posting in entry.postings:
                acct = posting[0]
                prev = first_used.get(acct)
                if prev is None or edate < prev.date:
                    first_used[acct] = entry
        elif t is open_type:
            acct = entry.account
            opened_accounts.add(acct)
            prev = first_used.get(acct)
            if prev is None or entry.date < prev.date:
                first_used[acct] = entry
        elif hasattr(entry, 'account'):
            acct = entry.account
            prev = first_used.get(acct)
            if prev is None or entry.date < prev.date:
                first_used[acct] = entry

    new_entries: list[Directive] = []
    for index, (acct, first_entry) in enumerate(sorted(first_used.items())):
        if acct not in opened_accounts:
            meta = new_metadata('<auto_accounts>', index)
            new_entries.append(Open(meta, first_entry.date, acct, None, None))

    if new_entries:
        new_entries.extend(entries)
        new_entries.sort(key=entry_sortkey)
        return new_entries, []
    return entries if isinstance(entries, list) else list(entries), []
