from collections.abc import Sequence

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
    opened_accounts = {entry.account for entry in entries if isinstance(entry, Open)}
    first_used: dict[str, Directive] = {}
    for entry in entries:
        if isinstance(entry, Transaction):
            for posting in entry.postings:
                if (
                    posting.account not in first_used
                    or entry.date < first_used[posting.account].date
                ):
                    first_used[posting.account] = entry
        elif hasattr(entry, 'account'):
            acct: str = entry.account  # type: ignore[attr-defined]
            if acct not in first_used or entry.date < first_used[acct].date:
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
    return list(entries), []
