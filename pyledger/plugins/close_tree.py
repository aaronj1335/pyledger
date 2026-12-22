from collections.abc import Sequence

from ..types import Close, Directive, LedgerError, Open, Options, new_metadata

__plugins__ = ('close_tree',)


def close_tree(
    entries: Sequence[Directive],
    _options_map: Options,
) -> tuple[list[Directive], list[LedgerError]]:
    new_entries: list[Directive] = []
    errors: list[LedgerError] = []

    opens = {entry.account for entry in entries if isinstance(entry, Open)}
    closes = {entry.account for entry in entries if isinstance(entry, Close)}

    for entry in entries:
        if isinstance(entry, Close):
            prefix = f'{entry.account}:'
            subaccounts = sorted(
                account
                for account in opens
                if account.startswith(prefix) and account not in closes
            )
            for subacc in subaccounts:
                meta = new_metadata('<beancount.plugins.close_tree>', 0)
                new_entries.append(Close(meta, entry.date, subacc))
                closes.add(subacc)
            if entry.account in opens:
                new_entries.append(entry)
        else:
            new_entries.append(entry)

    return new_entries, errors
