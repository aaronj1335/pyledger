from collections.abc import Sequence
from typing import NamedTuple

from .. import account as account_mod
from ..types import (
    Balance,
    Directive,
    LedgerError,
    Meta,
    Open,
    Options,
    Transaction,
    new_metadata,
)

__plugins__ = ('validate_leaf_only',)


class LeafOnlyError(NamedTuple):
    source: Meta
    message: str
    entry: Directive | None


def validate_leaf_only(
    entries: Sequence[Directive],
    _options_map: Options,
) -> tuple[list[Directive], list[LedgerError]]:
    all_accounts: set[str] = set()
    accounts_with_postings: set[str] = set()
    open_entries: dict[str, Open] = {}

    for entry in entries:
        if isinstance(entry, Open):
            all_accounts.add(entry.account)
            open_entries.setdefault(entry.account, entry)
        elif isinstance(entry, Transaction):
            for posting in entry.postings:
                all_accounts.add(posting.account)
                accounts_with_postings.add(posting.account)
        elif isinstance(entry, Balance):
            all_accounts.add(entry.account)
        elif hasattr(entry, 'account'):
            acct: str = entry.account  # type: ignore[attr-defined]
            all_accounts.add(acct)
            accounts_with_postings.add(acct)

    parent_accounts: set[str] = set()
    for acct in all_accounts:
        parent = account_mod.parent(acct)
        while parent:
            parent_accounts.add(parent)
            parent = account_mod.parent(parent)

    default_meta = new_metadata('<leafonly>', 0)
    errors: list[LedgerError] = []
    for acct in sorted(accounts_with_postings & parent_accounts):
        open_entry = open_entries.get(acct)
        errors.append(
            LeafOnlyError(
                open_entry.meta if open_entry is not None else default_meta,
                f"Non-leaf account '{acct}' has postings on it",
                open_entry,
            ),
        )

    return list(entries), errors
