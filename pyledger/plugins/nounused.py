from collections.abc import Sequence
from typing import NamedTuple

from ..types import (
    Directive,
    LedgerError,
    Meta,
    Open,
    Options,
    get_entry_accounts,
)

__plugins__ = ('validate_unused_accounts',)


class UnusedAccountError(NamedTuple):
    source: Meta
    message: str
    entry: Directive | None


def validate_unused_accounts(
    entries: Sequence[Directive],
    _options_map: Options,
) -> tuple[list[Directive], list[LedgerError]]:
    open_map: dict[str, Open] = {}
    referenced_accounts: set[str] = set()
    for entry in entries:
        if isinstance(entry, Open):
            open_map[entry.account] = entry
            continue
        referenced_accounts.update(get_entry_accounts(entry))

    errors: list[LedgerError] = [
        UnusedAccountError(
            open_entry.meta,
            f"Unused account '{account}'",
            open_entry,
        )
        for account, open_entry in open_map.items()
        if account not in referenced_accounts
    ]
    return list(entries), errors
