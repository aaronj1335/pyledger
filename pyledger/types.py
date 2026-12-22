import datetime
import enum
import re
from collections.abc import Iterable, Iterator, Sequence
from decimal import Decimal
from typing import Any, NamedTuple, Protocol, cast

from .account import Account
from .display_context import DEFAULT_FORMATTER, DisplayFormatter
from .number import MISSING, NUMBER_RE, ZERO, D

Currency = str
Flag = str
Meta = dict[str, Any]
Options = dict[str, Any]

EMPTY_SET: frozenset[str] = frozenset()

CURRENCY_RE = (
    r"[A-Z][A-Z0-9'._-]*[A-Z0-9]?\b"
    r"|/[0-9'._-]*+[A-Z](?:[A-Z0-9'._-]*[A-Z0-9])?"
)

_AMOUNT_RE = re.compile(rf'\s*({NUMBER_RE})\s+({CURRENCY_RE})\s*$')
_POSITION_RE = re.compile(
    rf'\s*({NUMBER_RE})\s+({CURRENCY_RE})(?:\s+\{{([^}}]*)\}})?\s*$',
)
_COST_AMOUNT_RE = re.compile(
    rf'({NUMBER_RE})\s*(?:#\s*({NUMBER_RE}))?\s+({CURRENCY_RE})$',
)
_COST_DATE_RE = re.compile(r'(\d\d\d\d)[-/](\d\d)[-/](\d\d)$')
_COST_LABEL_RE = re.compile(r'"([^"]*)"$')

CURRENCY_ORDER: dict[str, int] = {
    'USD': 0,
    'EUR': 1,
    'JPY': 2,
    'CAD': 3,
    'GBP': 4,
    'AUD': 5,
    'NZD': 6,
    'CHF': 7,
}
_NCURRENCIES = len(CURRENCY_ORDER)


@enum.unique
class Booking(enum.Enum):
    STRICT = 'STRICT'
    STRICT_WITH_SIZE = 'STRICT_WITH_SIZE'
    NONE = 'NONE'
    AVERAGE = 'AVERAGE'
    FIFO = 'FIFO'
    LIFO = 'LIFO'
    HIFO = 'HIFO'


class Amount(NamedTuple):
    number: Decimal
    currency: str

    def to_string(self, dformat: DisplayFormatter = DEFAULT_FORMATTER) -> str:
        number_fmt = dformat.format(self.number, self.currency)
        return f'{number_fmt} {self.currency}'

    def __str__(self) -> str:
        return self.to_string()

    def __repr__(self) -> str:
        return self.to_string()

    def __bool__(self) -> bool:
        return self.number != ZERO

    def __neg__(self) -> Amount:
        return Amount(-self.number, self.currency)

    def __abs__(self) -> Amount:
        return Amount(abs(self.number), self.currency)

    def __mul__(self, scalar: Decimal) -> Amount:  # type: ignore[override]
        return Amount(self.number * scalar, self.currency)

    def __add__(self, other: object) -> Amount:
        if not isinstance(other, Amount):
            return NotImplemented
        if self.currency != other.currency:
            raise ValueError(
                f'Unmatching currencies for operation on {self} and {other}',
            )
        return Amount(self.number + other.number, self.currency)

    def __sub__(self, other: object) -> Amount:
        if not isinstance(other, Amount):
            return NotImplemented
        if self.currency != other.currency:
            raise ValueError(
                f'Unmatching currencies for operation on {self} and {other}',
            )
        return Amount(self.number - other.number, self.currency)

    @staticmethod
    def from_string(string: str) -> Amount:
        match = _AMOUNT_RE.match(string)
        if match is None:
            raise ValueError(f"Invalid string for amount: '{string}'")
        return Amount(D(match.group(1)), match.group(2))


def amount_add(a: Amount, b: Amount) -> Amount:
    if a.currency != b.currency:
        raise ValueError(f'Unmatching currencies for operation on {a} and {b}')
    return Amount(a.number + b.number, a.currency)


def amount_sub(a: Amount, b: Amount) -> Amount:
    if a.currency != b.currency:
        raise ValueError(f'Unmatching currencies for operation on {a} and {b}')
    return Amount(a.number - b.number, a.currency)


def amount_mul(a: Amount, scalar: Decimal) -> Amount:
    return Amount(a.number * scalar, a.currency)


def amount_div(a: Amount, scalar: Decimal) -> Amount:
    return Amount(a.number / scalar, a.currency)


def amount_abs(a: Amount) -> Amount:
    return Amount(abs(a.number), a.currency)


class IncompleteAmount(NamedTuple):
    number: Decimal | type[MISSING] | None
    currency: str | type[MISSING] | None

    def to_string(self, dformat: DisplayFormatter = DEFAULT_FORMATTER) -> str:
        if isinstance(self.number, Decimal):
            currency_str = self.currency if isinstance(self.currency, str) else ''
            number_fmt = dformat.format(self.number, currency_str or '__default__')
        elif self.number is MISSING or self.number is None:
            number_fmt = ''
        else:
            number_fmt = str(self.number)
        currency_out = '' if self.currency is None else str(self.currency)
        return f'{number_fmt} {currency_out}'

    def __str__(self) -> str:
        return self.to_string()

    def __repr__(self) -> str:
        return self.to_string()


class Cost(NamedTuple):
    number: Decimal
    currency: str
    date: datetime.date | None
    label: str | None = None


class CostSpec(NamedTuple):
    number_per: Decimal | type[MISSING] | None
    number_total: Decimal | type[MISSING] | None
    currency: str | type[MISSING] | None
    date: datetime.date | None
    label: str | None
    merge: bool = False


def cost_to_str(
    cost: Cost | CostSpec,
    dformat: DisplayFormatter = DEFAULT_FORMATTER,
    detail: bool = True,
) -> str:
    strlist: list[str] = []
    if isinstance(cost, Cost):
        if isinstance(cost.number, Decimal):
            strlist.append(Amount(cost.number, cost.currency).to_string(dformat))
        elif isinstance(cost.currency, str):
            strlist.append(cost.currency)
        if detail:
            if cost.date:
                strlist.append(cost.date.isoformat())
            if cost.label:
                strlist.append(f'"{cost.label}"')
    elif isinstance(cost, CostSpec):
        if isinstance(cost.number_per, Decimal) or isinstance(
            cost.number_total, Decimal,
        ):
            amountlist: list[str] = []
            if isinstance(cost.number_per, Decimal):
                amountlist.append(dformat.format(cost.number_per))
            if isinstance(cost.number_total, Decimal):
                amountlist.extend(('#', dformat.format(cost.number_total)))
            if isinstance(cost.currency, str):
                amountlist.append(cost.currency)
            strlist.append(' '.join(amountlist))
        if detail:
            if cost.date:
                strlist.append(cost.date.isoformat())
            if cost.label:
                strlist.append(f'"{cost.label}"')
            if cost.merge:
                strlist.append('*')
    return ', '.join(strlist)


def position_to_string(
    pos: Position | Posting | RawPosting,
    dformat: DisplayFormatter = DEFAULT_FORMATTER,
    detail: bool = True,
) -> str:
    units = pos.units
    pos_str = units.to_string(dformat) if units is not None else ''
    if pos.cost is not None:
        pos_str = f'{pos_str} {{{cost_to_str(pos.cost, dformat, detail)}}}'
    return pos_str


class Position(NamedTuple):
    units: Amount
    cost: Cost | None = None

    def to_string(
        self,
        dformat: DisplayFormatter = DEFAULT_FORMATTER,
        detail: bool = True,
    ) -> str:
        return position_to_string(self, dformat, detail)

    def __str__(self) -> str:
        return self.to_string()

    def __repr__(self) -> str:
        return self.to_string()

    def sortkey(self) -> tuple[int, Decimal, str, Decimal]:
        currency = self.units.currency
        order_units = CURRENCY_ORDER.get(currency, _NCURRENCIES + len(currency))
        if self.cost is not None:
            cost_number = self.cost.number
            cost_currency = self.cost.currency
        else:
            cost_number = ZERO
            cost_currency = ''
        return (order_units, cost_number, cost_currency, self.units.number)

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, Position):
            return NotImplemented
        return self.sortkey() < other.sortkey()

    def currency_pair(self) -> tuple[str, str | None]:
        return (self.units.currency, self.cost.currency if self.cost else None)

    def __neg__(self) -> Position:
        return Position(-self.units, self.cost)

    def __abs__(self) -> Position:
        return Position(abs(self.units), self.cost)

    def __mul__(self, scalar: Decimal) -> Position:  # type: ignore[override]
        return Position(self.units * scalar, self.cost)

    def is_negative_at_cost(self) -> bool:
        return self.units.number < ZERO and self.cost is not None

    @staticmethod
    def from_string(string: str) -> Position:
        match = _POSITION_RE.match(string)
        if match is None:
            raise ValueError(f"Invalid string for position: '{string}'")
        number = D(match.group(1))
        currency = match.group(2)
        cost_expression = match.group(3)
        if cost_expression:
            cost_number: Decimal | None = None
            cost_currency: str | None = None
            cost_date: datetime.date | None = None
            label: str | None = None
            for raw_expr in re.split(r'[,/]', cost_expression):
                expr = raw_expr.strip()
                m = _COST_AMOUNT_RE.match(expr)
                if m is not None:
                    per_str, total_str, cost_currency = m.group(1, 2, 3)
                    per_num = D(per_str) if per_str else ZERO
                    total_num = D(total_str) if total_str else ZERO
                    if total_num:
                        per_num = (number * per_num + total_num) / number
                    cost_number = per_num
                    continue
                m = _COST_DATE_RE.match(expr)
                if m is not None:
                    cost_date = datetime.date(
                        int(m.group(1)), int(m.group(2)), int(m.group(3)),
                    )
                    continue
                m = _COST_LABEL_RE.match(expr)
                if m is not None:
                    label = m.group(1)
                    continue
                if expr == '*':
                    raise ValueError('Merge-code not supported in string constructor.')
                raise ValueError(f"Invalid cost component: '{expr}'")
            if cost_number is None or cost_currency is None:
                raise ValueError(f'Missing cost number or currency in: {string!r}')
            cost: Cost | None = Cost(
                cost_number,
                cost_currency,
                cast('datetime.date', cost_date),
                label,
            )
        else:
            cost = None
        return Position(Amount(number, currency), cost)

    @staticmethod
    def from_amounts(units: Amount, cost_amount: Amount | None = None) -> Position:
        cost = (
            Cost(
                cost_amount.number,
                cost_amount.currency,
                cast('datetime.date', None),
                None,
            )
            if cost_amount is not None
            else None
        )
        return Position(units, cost)


class Posting(NamedTuple):
    account: Account
    units: Amount
    cost: Cost | None = None
    price: Amount | None = None
    flag: Flag | None = None
    meta: Meta | None = None


class RawPosting(NamedTuple):
    account: Account
    units: Amount | IncompleteAmount | None = None
    cost: Cost | CostSpec | None = None
    price: Amount | IncompleteAmount | None = None
    flag: Flag | None = None
    meta: Meta | None = None


AnyPosting = Posting | RawPosting


class Transaction(NamedTuple):
    meta: Meta
    date: datetime.date
    flag: Flag
    payee: str | None
    narration: str | None
    tags: frozenset[str]
    links: frozenset[str]
    postings: list[Posting]


class RawTransaction(NamedTuple):
    meta: Meta
    date: datetime.date
    flag: Flag
    payee: str | None
    narration: str | None
    tags: frozenset[str]
    links: frozenset[str]
    postings: list[AnyPosting]


AnyTransaction = Transaction | RawTransaction


class TxnPosting(NamedTuple):
    txn: Transaction
    posting: Posting


class Open(NamedTuple):
    meta: Meta
    date: datetime.date
    account: Account
    currencies: list[Currency] | None
    booking: Booking | None


class Close(NamedTuple):
    meta: Meta
    date: datetime.date
    account: Account


class Commodity(NamedTuple):
    meta: Meta
    date: datetime.date
    currency: Currency


class Pad(NamedTuple):
    meta: Meta
    date: datetime.date
    account: Account
    source_account: Account


class Balance(NamedTuple):
    meta: Meta
    date: datetime.date
    account: Account
    amount: Amount
    tolerance: Decimal | None
    diff_amount: Amount | None


class Note(NamedTuple):
    meta: Meta
    date: datetime.date
    account: Account
    comment: str
    tags: frozenset[str] | None = EMPTY_SET
    links: frozenset[str] | None = EMPTY_SET


class Event(NamedTuple):
    meta: Meta
    date: datetime.date
    type: str
    description: str


class Query(NamedTuple):
    meta: Meta
    date: datetime.date
    name: str
    query_string: str


class Price(NamedTuple):
    meta: Meta
    date: datetime.date
    currency: Currency
    amount: Amount


class Document(NamedTuple):
    meta: Meta
    date: datetime.date
    account: Account
    filename: str
    tags: frozenset[str] | None = EMPTY_SET
    links: frozenset[str] | None = EMPTY_SET


class ValueType(NamedTuple):
    value: Any
    dtype: Any


class Custom(NamedTuple):
    meta: Meta
    date: datetime.date
    type: str
    values: list[ValueType]


ALL_DIRECTIVES = (
    Open,
    Close,
    Commodity,
    Pad,
    Balance,
    Transaction,
    Note,
    Event,
    Query,
    Price,
    Document,
    Custom,
)

Directive = (
    Open
    | Close
    | Commodity
    | Pad
    | Balance
    | Transaction
    | Note
    | Event
    | Query
    | Price
    | Document
    | Custom
)

RawDirective = (
    Open
    | Close
    | Commodity
    | Pad
    | Balance
    | Transaction
    | RawTransaction
    | Note
    | Event
    | Query
    | Price
    | Document
    | Custom
)

Directives = list[Directive]
Entries = list[Directive]
RawDirectives = list[RawDirective]


class LedgerError(Protocol):
    @property
    def source(self) -> Meta: ...
    @property
    def message(self) -> str: ...
    @property
    def entry(self) -> RawDirective | Sequence[RawDirective] | None: ...


class LexerError(NamedTuple):
    source: Meta
    message: str
    entry: None = None


class ParserError(NamedTuple):
    source: Meta
    message: str
    entry: RawDirective | None = None


class ParserSyntaxError(NamedTuple):
    source: Meta
    message: str
    entry: None = None


class DeprecatedError(NamedTuple):
    source: Meta
    message: str
    entry: None = None


class LoadError(NamedTuple):
    source: Meta
    message: str
    entry: None = None


class BookingError(NamedTuple):
    source: Meta
    message: str
    entry: RawDirective | None = None


class CategorizationError(NamedTuple):
    source: Meta
    message: str
    entry: RawDirective | None = None


class ReductionError(NamedTuple):
    source: Meta
    message: str
    entry: RawDirective | None = None


class AmbiguousMatchError(NamedTuple):
    source: Meta
    message: str
    entry: RawDirective | None = None


class InterpolationError(NamedTuple):
    source: Meta
    message: str
    entry: RawDirective | None = None


class SelfReduxError(NamedTuple):
    source: Meta
    message: str
    entry: RawDirective | None = None


class BalanceError(NamedTuple):
    source: Meta
    message: str
    entry: Balance | None = None


class PadError(NamedTuple):
    source: Meta
    message: str
    entry: Pad | None = None


class DocumentError(NamedTuple):
    source: Meta
    message: str
    entry: Document | None = None


class ValidationError(NamedTuple):
    source: Meta
    message: str
    entry: Directive | None = None


class ImplicitPriceError(NamedTuple):
    source: Meta
    message: str
    entry: Directive | None = None


SORT_ORDER: dict[type, int] = {
    Open: -2,
    Balance: -1,
    Document: 1,
    Close: 2,
}


def new_metadata(
    filename: str,
    lineno: int,
    kvlist: Meta | Iterable[tuple[str, Any]] | None = None,
) -> Meta:
    meta: Meta = {'filename': filename, 'lineno': lineno}
    if kvlist:
        meta.update(kvlist)
    return meta


def entry_sortkey(entry: RawDirective) -> tuple[datetime.date, int, int]:
    return (entry.date, SORT_ORDER.get(type(entry), 0), entry.meta['lineno'])


def posting_sortkey(
    entry: RawDirective | TxnPosting,
) -> tuple[datetime.date, int, int]:
    if isinstance(entry, TxnPosting):
        txn = entry.txn
        return (txn.date, SORT_ORDER.get(type(txn), 0), txn.meta['lineno'])
    return (entry.date, SORT_ORDER.get(type(entry), 0), entry.meta['lineno'])


def create_simple_posting(
    entry: Transaction,
    account: Account,
    number: Decimal | str | int,
    currency: Currency,
) -> Posting:
    units = Amount(D(number), currency)
    posting = Posting(account, units, None, None, None, None)
    entry.postings.append(posting)
    return posting


def sort_entries(entries: Sequence[Directive]) -> list[Directive]:
    return sorted(entries, key=entry_sortkey)


def filter_txns(entries: Iterable[Directive]) -> Iterator[Transaction]:
    for entry in entries:
        if isinstance(entry, Transaction):
            yield entry


def get_entry(posting_or_entry: Directive | TxnPosting) -> Directive:
    if isinstance(posting_or_entry, TxnPosting):
        return posting_or_entry.txn
    return posting_or_entry


def posting_has_conversion(posting: AnyPosting) -> bool:
    return posting.cost is None and posting.price is not None


def transaction_has_conversion(transaction: AnyTransaction) -> bool:
    return any(posting_has_conversion(p) for p in transaction.postings)


def get_entry_accounts(entry: RawDirective) -> set[Account]:
    match entry:
        case Transaction() | RawTransaction():
            return {posting.account for posting in entry.postings}
        case Open() | Close() | Balance() | Note() | Document():
            return {entry.account}
        case Pad():
            return {entry.account, entry.source_account}
        case _:
            return set()


def get_accounts(entries: Iterable[RawDirective]) -> set[Account]:
    accounts: set[Account] = set()
    for entry in entries:
        accounts.update(get_entry_accounts(entry))
    return accounts


def get_account_open_close(
    entries: Iterable[RawDirective],
) -> dict[Account, tuple[Open | None, Close | None]]:
    open_close_map: dict[Account, list[Open | Close | None]] = {}
    for entry in entries:
        if isinstance(entry, Open):
            pair = open_close_map.setdefault(entry.account, [None, None])
            pair[0] = entry
        elif isinstance(entry, Close):
            pair = open_close_map.setdefault(entry.account, [None, None])
            pair[1] = entry
    return {
        acct: (
            pair[0] if isinstance(pair[0], Open) else None,
            pair[1] if isinstance(pair[1], Close) else None,
        )
        for acct, pair in open_close_map.items()
    }


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def sanity_check_types(
    entry: RawDirective,
    allow_none_for_tags_and_links: bool = False,
) -> None:
    _require(
        isinstance(entry, (*ALL_DIRECTIVES, RawTransaction)),
        'Invalid directive type',
    )
    _require(isinstance(entry.meta, dict), 'Invalid type for meta')
    _require('filename' in entry.meta, 'Missing filename in metadata')
    _require('lineno' in entry.meta, 'Missing line number in metadata')
    _require(isinstance(entry.date, datetime.date), 'Invalid date type')
    if isinstance(entry, (Transaction, RawTransaction)):
        _require(isinstance(entry.flag, str), 'Invalid flag type')
        _require(isinstance(entry.payee, (type(None), str)), 'Invalid payee type')
        _require(
            isinstance(entry.narration, (type(None), str)),
            'Invalid narration type',
        )
        set_types: tuple[type, ...] = (
            (type(None), set, frozenset)
            if allow_none_for_tags_and_links
            else (set, frozenset)
        )
        _require(
            isinstance(entry.tags, set_types),
            f'Invalid tags type: {type(entry.tags)}',
        )
        _require(
            isinstance(entry.links, set_types),
            f'Invalid links type: {type(entry.links)}',
        )
        _require(isinstance(entry.postings, list), 'Invalid postings list type')
        for posting in entry.postings:
            _require(
                isinstance(posting, (Posting, RawPosting)),
                'Invalid posting type',
            )
            _require(isinstance(posting.account, str), 'Invalid account type')
            _require(
                isinstance(posting.units, (Amount, IncompleteAmount, type(None))),
                'Invalid units type',
            )
            _require(
                isinstance(posting.cost, (Cost, CostSpec, type(None))),
                'Invalid cost type',
            )
            _require(
                isinstance(posting.price, (Amount, IncompleteAmount, type(None))),
                'Invalid price type',
            )
            _require(
                isinstance(posting.flag, (str, type(None))),
                'Invalid flag type',
            )
