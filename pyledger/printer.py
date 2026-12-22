import datetime
import enum
import io
import re
import sys
import textwrap
from collections.abc import Iterable, Sequence
from decimal import Decimal
from typing import IO, Any

from . import account as account_mod
from . import interpolate
from .display_context import (
    DEFAULT_DISPLAY_CONTEXT,
    DisplayContext,
    DisplayFormatter,
    Precision,
)
from .inventory import Inventory, get_weight
from .types import (
    Amount,
    AnyPosting,
    AnyTransaction,
    Balance,
    Close,
    Commodity,
    Cost,
    Custom,
    Document,
    Event,
    LedgerError,
    Meta,
    Note,
    Open,
    Pad,
    Posting,
    Price,
    Query,
    RawDirective,
    RawPosting,
    RawTransaction,
    Transaction,
    position_to_string,
)

_UPPER_RE = re.compile(r'[A-Z]')


def escape_string(string: str) -> str:
    return string.replace('\\', '\\\\').replace('"', '\\"')


def render_flag(inflag: str | None) -> str:
    return inflag or ''


def render_source(meta: Meta) -> str:
    return f"{meta['filename']}:{meta['lineno']}:"


def align_position_strings(strings: Iterable[str]) -> tuple[list[str], int]:
    max_before = 0
    max_after = 0
    max_unknown = 0

    string_items: list[tuple[int | None, str]] = []
    search = _UPPER_RE.search
    for string in strings:
        match = search(string)
        if match is not None:
            index = match.start()
            if index != 0:
                max_before = max(index, max_before)
                max_after = max(len(string) - index, max_after)
                string_items.append((index, string))
                continue
        max_unknown = max(len(string), max_unknown)
        string_items.append((None, string))

    max_total = max(max_before + max_after, max_unknown)
    max_after_prime = max_total - max_before
    fmt = f'{{:>{max_before}}}{{:{max_after_prime}}}'.format
    fmt_unknown = f'{{:<{max_total}}}'.format

    aligned: list[str] = []
    for index, string in string_items:
        if index is not None:
            aligned.append(fmt(string[:index], string[index:]))
        else:
            aligned.append(fmt_unknown(string))
    return aligned, max_total


class EntryPrinter:
    META_IGNORE: frozenset[str] = frozenset({'filename', 'lineno'})

    def __init__(
        self,
        dcontext: DisplayContext | None = None,
        render_weight: bool = False,
        min_width_account: int | None = None,
        prefix: str | None = None,
        stringify_invalid_types: bool = False,
        write_source: bool = False,
    ) -> None:
        self.dcontext = dcontext or DEFAULT_DISPLAY_CONTEXT
        self.dformat: DisplayFormatter = self.dcontext.build(
            precision=Precision.MOST_COMMON,
        )
        self.dformat_max: DisplayFormatter = self.dcontext.build(
            precision=Precision.MAXIMUM,
        )
        self.render_weight = render_weight
        self.min_width_account = min_width_account
        self.prefix = prefix or '  '
        self.stringify_invalid_types = stringify_invalid_types
        self.write_source = write_source

    def __call__(self, obj: RawDirective | AnyPosting) -> str:
        oss = io.StringIO()
        if not isinstance(obj, (Posting, RawPosting)):
            self.write_entry_source(obj.meta, oss, prefix='')
        match obj:
            case Transaction() | RawTransaction():
                self._transaction(obj, oss)
            case Posting() | RawPosting():
                self._posting(obj, oss)
            case Balance():
                self._balance(obj, oss)
            case Note():
                self._note(obj, oss)
            case Document():
                self._document(obj, oss)
            case Pad():
                self._pad(obj, oss)
            case Open():
                self._open(obj, oss)
            case Close():
                self._close(obj, oss)
            case Commodity():
                self._commodity(obj, oss)
            case Price():
                self._price(obj, oss)
            case Event():
                self._event(obj, oss)
            case Query():
                self._query(obj, oss)
            case Custom():
                self._custom(obj, oss)
        return oss.getvalue()

    def write_metadata(
        self,
        meta: Meta | None,
        oss: io.StringIO,
        prefix: str | None = None,
    ) -> None:
        if meta is None:
            return
        indent_prefix = self.prefix if prefix is None else prefix
        for key, value in meta.items():
            if key in self.META_IGNORE or key.startswith('__'):
                continue
            value_str: str | None = None
            if isinstance(value, str):
                value_str = f'"{escape_string(value)}"'
            elif isinstance(value, bool):
                value_str = 'TRUE' if value else 'FALSE'
            elif isinstance(value, (Decimal, datetime.date, Amount, enum.Enum)):
                value_str = str(value)
            elif isinstance(value, (dict, Inventory)):
                pass
            elif value is None:
                value_str = ''
            elif self.stringify_invalid_types:
                value_str = str(value)
            else:
                raise ValueError(f"Unexpected value: '{value!r}'")
            if value_str is not None:
                oss.write(f'{indent_prefix}{key}: {value_str}\n')

    def write_entry_source(
        self,
        meta: Meta,
        oss: io.StringIO,
        prefix: str | None = None,
    ) -> None:
        if not self.write_source:
            return
        indent_prefix = self.prefix if prefix is None else prefix
        oss.write(f'{indent_prefix}; source: {render_source(meta)}\n')

    def _transaction(self, entry: AnyTransaction, oss: io.StringIO) -> None:
        strings: list[str] = []
        if entry.payee:
            strings.append(f'"{escape_string(entry.payee)}"')
        if entry.narration:
            strings.append(f'"{escape_string(entry.narration)}"')
        elif entry.payee:
            strings.append('""')

        if entry.tags:
            for tag in sorted(entry.tags):
                strings.append(f'#{tag}')
        if entry.links:
            for link in sorted(entry.links):
                strings.append(f'^{link}')

        flag_str = render_flag(entry.flag)
        oss.write(f'{entry.date} {flag_str} {" ".join(strings)}\n')
        self.write_metadata(entry.meta, oss)

        rows = [self.render_posting_strings(p) for p in entry.postings]
        strs_account = [row[0] for row in rows]
        width_account = (
            max(len(a) for a in strs_account) if strs_account else 1
        )
        strs_position, width_position = align_position_strings(row[1] for row in rows)
        strs_weight, width_weight = align_position_strings(row[2] for row in rows)

        if self.min_width_account and self.min_width_account > width_account:
            width_account = self.min_width_account

        non_trivial_balance = (
            any(map(interpolate.has_nontrivial_balance, entry.postings))
            if self.render_weight and width_weight > 0
            else False
        )
        if non_trivial_balance:
            for posting, acct_s, pos_s, wt_s in zip(
                entry.postings, strs_account, strs_position, strs_weight, strict=True,
            ):
                line = (
                    f'{self.prefix}{acct_s:{width_account}}  '
                    f'{pos_s:{width_position}}  '
                    f'; {wt_s:{max(1, width_weight)}}'
                ).rstrip()
                oss.write(f'{line}\n')
                if posting.meta:
                    self.write_metadata(posting.meta, oss, '    ')
        else:
            for posting, acct_s, pos_s in zip(
                entry.postings, strs_account, strs_position, strict=True,
            ):
                line = (
                    f'{self.prefix}{acct_s:{width_account}}  '
                    f'{pos_s:{max(1, width_position)}}'
                ).rstrip()
                oss.write(f'{line}\n')
                if posting.meta:
                    self.write_metadata(posting.meta, oss, '    ')

    def render_posting_strings(
        self, posting: AnyPosting,
    ) -> tuple[str, str, str]:
        flag = f'{render_flag(posting.flag)} ' if posting.flag else ''
        flag_account = flag + posting.account

        weight_str = ''
        if posting.units is not None:
            position_str = position_to_string(posting, self.dformat)
            if isinstance(posting.units, Amount) and (
                posting.cost is None or isinstance(posting.cost, Cost)
            ):
                weight_str = str(get_weight(posting))
        else:
            position_str = ''

        if posting.price is not None:
            position_str += f' @ {posting.price.to_string(self.dformat_max)}'

        return flag_account, position_str, weight_str

    def _posting(self, posting: AnyPosting, oss: io.StringIO) -> None:
        flag_account, position_str, weight_str = self.render_posting_strings(posting)
        oss.write(
            f'{self.prefix}{flag_account:64} {position_str} ; {weight_str}\n'.rstrip(),
        )
        if posting.meta:
            self.write_metadata(posting.meta, oss, '    ')

    def _balance(self, entry: Balance, oss: io.StringIO) -> None:
        comment = f'   ; Diff: {entry.diff_amount}' if entry.diff_amount else ''
        number_str = self.dformat.format(entry.amount.number, entry.amount.currency)
        tolerance = ''
        if entry.tolerance is not None:
            tol_fmt = self.dformat.format(entry.tolerance, entry.amount.currency)
            tolerance = f'~ {tol_fmt} '
        oss.write(
            f'{entry.date} balance {entry.account:47} {number_str} '
            f'{tolerance}{entry.amount.currency}{comment}\n',
        )
        self.write_metadata(entry.meta, oss)

    @staticmethod
    def _write_tags_and_links(
        oss: io.StringIO,
        tags: Iterable[str] | None,
        links: Iterable[str] | None,
    ) -> None:
        if tags:
            oss.writelines(f' #{tag}' for tag in sorted(tags))
        if links:
            oss.writelines(f' ^{link}' for link in sorted(links))

    def _note(self, entry: Note, oss: io.StringIO) -> None:
        oss.write(f'{entry.date} note {entry.account} "{entry.comment}"')
        self._write_tags_and_links(oss, entry.tags, entry.links)
        oss.write('\n')
        self.write_metadata(entry.meta, oss)

    def _document(self, entry: Document, oss: io.StringIO) -> None:
        oss.write(f'{entry.date} document {entry.account} "{entry.filename}"')
        self._write_tags_and_links(oss, entry.tags, entry.links)
        oss.write('\n')
        self.write_metadata(entry.meta, oss)

    def _pad(self, entry: Pad, oss: io.StringIO) -> None:
        oss.write(f'{entry.date} pad {entry.account} {entry.source_account}\n')
        self.write_metadata(entry.meta, oss)

    def _open(self, entry: Open, oss: io.StringIO) -> None:
        currencies = ','.join(entry.currencies or ())
        booking = f'"{entry.booking.name}"' if entry.booking is not None else ''
        line = f'{entry.date} open {entry.account:47} {currencies} {booking}'.rstrip()
        oss.write(f'{line}\n')
        self.write_metadata(entry.meta, oss)

    def _close(self, entry: Close, oss: io.StringIO) -> None:
        oss.write(f'{entry.date} close {entry.account}\n')
        self.write_metadata(entry.meta, oss)

    def _commodity(self, entry: Commodity, oss: io.StringIO) -> None:
        oss.write(f'{entry.date} commodity {entry.currency}\n')
        self.write_metadata(entry.meta, oss)

    def _price(self, entry: Price, oss: io.StringIO) -> None:
        amount_str = entry.amount.to_string(self.dformat_max)
        oss.write(f'{entry.date} price {entry.currency:<22} {amount_str:>22}\n')
        self.write_metadata(entry.meta, oss)

    def _event(self, entry: Event, oss: io.StringIO) -> None:
        oss.write(f'{entry.date} event "{entry.type}" "{entry.description}"\n')
        self.write_metadata(entry.meta, oss)

    def _query(self, entry: Query, oss: io.StringIO) -> None:
        oss.write(f'{entry.date} query "{entry.name}" "{entry.query_string}"\n')
        self.write_metadata(entry.meta, oss)

    def _custom(self, entry: Custom, oss: io.StringIO) -> None:
        custom_values: list[str] = []
        for value, dtype in entry.values:
            if dtype is account_mod.TYPE:
                custom_values.append(str(value))
            elif isinstance(value, str):
                custom_values.append(f'"{value}"')
            elif isinstance(value, bool):
                custom_values.append('TRUE' if value else 'FALSE')
            elif isinstance(value, Decimal):
                custom_values.append(str(value))
            elif isinstance(value, datetime.date):
                custom_values.append(value.isoformat())
            elif isinstance(value, Amount):
                custom_values.append(value.to_string())
        oss.write(f'{entry.date} custom "{entry.type}" {" ".join(custom_values)}\n')
        self.write_metadata(entry.meta, oss)


def format_entry(
    entry: RawDirective,
    dcontext: DisplayContext | None = None,
    render_weights: bool = False,
    prefix: str | None = None,
    write_source: bool = False,
) -> str:
    return EntryPrinter(
        dcontext, render_weights, prefix=prefix, write_source=write_source,
    )(entry)


def print_entry(
    entry: RawDirective,
    dcontext: DisplayContext | None = None,
    render_weights: bool = False,
    file: IO[str] | None = None,
    write_source: bool = False,
) -> None:
    output = file if file is not None else sys.stdout
    output.write(
        format_entry(entry, dcontext, render_weights, write_source=write_source),
    )
    output.write('\n')


def print_entries(
    entries: Sequence[RawDirective],
    dcontext: DisplayContext | None = None,
    render_weights: bool = False,
    file: IO[str] | None = None,
    prefix: str | None = None,
    write_source: bool = False,
) -> None:
    output = file if file is not None else sys.stdout
    if prefix:
        output.write(prefix)
    previous_type: type | None = type(entries[0]) if entries else None
    eprinter = EntryPrinter(dcontext, render_weights, write_source=write_source)
    for entry in entries:
        entry_type = type(entry)
        if (
            entry_type in {Transaction, RawTransaction, Commodity}
            or entry_type is not previous_type
            or write_source
        ):
            output.write('\n')
            previous_type = entry_type
        output.write(eprinter(entry))


def format_error(error: LedgerError) -> str:
    oss = io.StringIO()
    oss.write(f'{render_source(error.source)} {error.message}\n')
    if error.entry is not None:
        entries: Any = (
            error.entry if isinstance(error.entry, list) else [error.entry]
        )
        error_string = '\n'.join(format_entry(entry) for entry in entries)
        oss.write('\n')
        oss.write(textwrap.indent(error_string, '   '))
        oss.write('\n')
    return oss.getvalue()


def print_error(error: LedgerError, file: IO[str] | None = None) -> None:
    output = file if file is not None else sys.stdout
    output.write(format_error(error))
    output.write('\n')


def print_errors(
    errors: Sequence[LedgerError],
    file: IO[str] | None = None,
    prefix: str | None = None,
) -> None:
    output = file if file is not None else sys.stdout
    if prefix:
        output.write(prefix)
    for error in errors:
        output.write(format_error(error))
        output.write('\n')
