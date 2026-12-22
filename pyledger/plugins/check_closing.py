import datetime
from collections.abc import Sequence

from ..number import ZERO
from ..types import (
    Amount,
    Balance,
    Directive,
    LedgerError,
    Options,
    Transaction,
    new_metadata,
)

__plugins__ = ('check_closing',)


def check_closing(
    entries: Sequence[Directive],
    _options_map: Options,
) -> tuple[list[Directive], list[LedgerError]]:
    new_entries: list[Directive] = []
    for entry in entries:
        if isinstance(entry, Transaction):
            new_postings = list(entry.postings)
            modified = False
            for idx, posting in enumerate(new_postings):
                if posting.meta and posting.meta.get('closing', False):
                    meta = posting.meta.copy()
                    del meta['closing']
                    new_postings[idx] = posting._replace(meta=meta)
                    modified = True

                    date = entry.date + datetime.timedelta(days=1)
                    balance = Balance(
                        new_metadata('<check_closing>', 0),
                        date,
                        posting.account,
                        Amount(ZERO, posting.units.currency),
                        None,
                        None,
                    )
                    new_entries.append(balance)
            out_entry: Directive = (
                entry._replace(postings=new_postings) if modified else entry
            )
            new_entries.append(out_entry)
        else:
            new_entries.append(entry)
    return new_entries, []
