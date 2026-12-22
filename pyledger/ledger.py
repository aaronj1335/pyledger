import datetime
import sys
from bisect import bisect_right
from collections.abc import Generator, Iterable, Mapping, Sequence
from decimal import Decimal
from functools import cached_property
from itertools import pairwise
from pathlib import Path
from typing import NamedTuple

from . import loader
from .ops.validation import ValidationFn
from .types import (
    Commodity,
    Cost,
    Directive,
    LedgerError,
    Meta,
    Open,
    Options,
    Posting,
    Price,
    Transaction,
)

PAGE_SIZE = 64
PAGE_SHIFT = 6
PAGE_MASK = PAGE_SIZE - 1


class LedgerLoadError(Exception):
    errors: tuple[LedgerError, ...]

    def __init__(self, errors: Sequence[LedgerError]) -> None:
        self.errors = tuple(errors)
        super().__init__(self.errors)


class Lot(NamedTuple):
    units: Decimal
    cost: Cost


def add_to_lots(lots: dict[Cost, Decimal], units: Decimal, cost: Cost) -> None:
    total = lots.get(cost, Decimal(0)) + units
    if total:
        lots[cost] = total
    else:
        lots.pop(cost, None)


def cost_basis(lots: Iterable[Lot]) -> Decimal:
    return sum((lot.cost.number * lot.units for lot in lots), Decimal(0))


class AccountBalance(NamedTuple):
    units: float
    cost_basis: float


ZERO_BALANCE = AccountBalance(0.0, 0.0)


def pages_for_size[T](size: int, fill: T) -> list[tuple[T, ...]]:
    page_count = (size + PAGE_MASK) >> PAGE_SHIFT
    return [(fill,) * PAGE_SIZE] * max(page_count, 1)


class PagedSnapshot[T]:
    __slots__ = ('_default', '_pages')

    def __init__(self, pages: tuple[tuple[T, ...], ...], default: T) -> None:
        self._pages = pages
        self._default = default

    def get_by_index(self, index: int) -> T:
        page_index = index >> PAGE_SHIFT
        if page_index >= len(self._pages):
            return self._default
        return self._pages[page_index][index & PAGE_MASK]

    def get_many(self, indices: Sequence[int]) -> list[T]:
        pages = self._pages
        page_count = len(pages)
        default = self._default
        return [
            pages[index >> PAGE_SHIFT][index & PAGE_MASK]
            if index >> PAGE_SHIFT < page_count
            else default
            for index in indices
        ]

    def __eq__(self, other: object) -> bool:
        if type(other) is type(self):
            return self._pages == other._pages  # type: ignore[attr-defined]
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self._pages)


class Balances(PagedSnapshot[AccountBalance]):
    __slots__ = ('_account_indices',)

    def __init__(
        self,
        pages: tuple[tuple[AccountBalance, ...], ...],
        account_indices: Mapping[str, int] | None = None,
    ) -> None:
        super().__init__(pages, ZERO_BALANCE)
        self._account_indices = account_indices

    def get_by_name(self, account_name: str) -> AccountBalance:
        if self._account_indices is None:
            return self._default
        index = self._account_indices.get(account_name)
        return self.get_by_index(index) if index is not None else self._default

    def __getitem__(self, account: int | str) -> AccountBalance:
        if isinstance(account, int):
            return self.get_by_index(account)
        return self.get_by_name(account)


class Values(PagedSnapshot[float]):
    __slots__ = ('_account_indices',)

    def __init__(
        self,
        pages: tuple[tuple[float, ...], ...],
        account_indices: Mapping[str, int] | None = None,
    ) -> None:
        super().__init__(pages, 0.0)
        self._account_indices = account_indices

    def get_by_name(self, account_name: str) -> float:
        if self._account_indices is None:
            return self._default
        index = self._account_indices.get(account_name)
        return self.get_by_index(index) if index is not None else self._default

    def __getitem__(self, account: int | str) -> float:
        if isinstance(account, int):
            return self.get_by_index(account)
        return self.get_by_name(account)


class SnapshotBuilder[T]:
    __slots__ = ('_dirty', '_pages')

    def __init__(self, size: int, fill: T) -> None:
        self._pages: list[tuple[T, ...]] = pages_for_size(size, fill)
        self._dirty: dict[int, list[T]] = {}

    def get(self, index: int) -> T:
        page_idx = index >> PAGE_SHIFT
        dirty_page = self._dirty.get(page_idx)
        if dirty_page is not None:
            return dirty_page[index & PAGE_MASK]
        return self._pages[page_idx][index & PAGE_MASK]

    def set(self, index: int, value: T) -> None:
        page_idx = index >> PAGE_SHIFT
        dirty = self._dirty
        page = dirty.get(page_idx)
        if page is None:
            page = list(self._pages[page_idx])
            dirty[page_idx] = page
        page[index & PAGE_MASK] = value

    def pages(self) -> tuple[tuple[T, ...], ...]:
        pages = self._pages
        dirty = self._dirty
        if dirty:
            for page_idx, page in dirty.items():
                pages[page_idx] = tuple(page)
            dirty.clear()
        return tuple(pages)


class PostingLite(NamedTuple):
    account_index: int
    account: str
    currency: str
    units: float
    cost: float | None

    def total_cost(self) -> float:
        return self.units * (1.0 if self.cost is None else self.cost)


class TransactionLite(NamedTuple):
    transaction_index: int
    source: Transaction
    date: datetime.date
    flag: str
    payee: str | None
    narration: str | None
    tags: frozenset[str]
    links: frozenset[str]
    postings: tuple[PostingLite, ...]
    account_indices: frozenset[int]
    meta: Meta

    def has_account(self, account: int | str) -> bool:
        if isinstance(account, int):
            return account in self.account_indices
        return any(posting.account == account for posting in self.postings)


class TransactionWithValues(NamedTuple):
    transaction: TransactionLite
    balances: Balances
    values: Values
    date: datetime.date

    @property
    def is_price_only(self) -> bool:
        return self.date != self.transaction.date


class BalanceForAccounts(NamedTuple):
    transaction: TransactionLite
    units: float
    currency: str
    cost: float
    total_cost: float
    total_value: float


class _Loaded(NamedTuple):
    directives: tuple[Directive, ...]
    errors: tuple[LedgerError, ...]
    options: Options


class _AccountIndex(NamedTuple):
    name_to_index: dict[str, int]
    index_to_name: tuple[str, ...]
    account_currencies: dict[int, str]


class _PriceHistory(NamedTuple):
    dates: tuple[datetime.date, ...]
    values: tuple[float, ...]


class _PriceSwitch(NamedTuple):
    date: datetime.date
    currency: str
    position: int


def _price_history(
    price_map: Mapping[str, Mapping[datetime.date, Price]],
    base_currency: str,
) -> dict[str, _PriceHistory]:
    result: dict[str, _PriceHistory] = {}
    for currency, prices in price_map.items():
        dates: list[datetime.date] = []
        values: list[float] = []
        for price_date, price in prices.items():
            if price.amount.currency == base_currency:
                dates.append(price_date)
                values.append(float(price.amount.number))
        if dates:
            result[currency] = _PriceHistory(tuple(dates), tuple(values))
    return result


def _price_switches(
    price_history: Mapping[str, _PriceHistory],
) -> list[_PriceSwitch]:
    switches: list[_PriceSwitch] = []
    for currency, history in price_history.items():
        for position, (earlier, later) in enumerate(pairwise(history.dates), start=1):
            switch_date = datetime.date.fromordinal(
                (earlier.toordinal() + later.toordinal() + 1) // 2,
            )
            switches.append(_PriceSwitch(switch_date, currency, position))
    switches.sort(key=lambda switch: switch.date)
    return switches


def _positions_for_indices(
    positions_by_index: Mapping[int, list[int]],
    indices: Iterable[int],
) -> list[int]:
    lists = [positions_by_index.get(idx, []) for idx in set(indices)]
    if not lists:
        return []
    if len(lists) == 1:
        return lists[0]
    return sorted(set().union(*lists))


def date_is_in_window(
    value: datetime.date | None,
    start: datetime.date | None,
    end: datetime.date | None,
) -> bool:
    if value is None:
        return False
    is_after_start = start is None or value >= start
    is_before_end = end is None or value < end
    return is_after_start and is_before_end


def transaction_is_in_window(
    transaction: Transaction | TransactionLite,
    start: datetime.date | None,
    end: datetime.date | None,
) -> bool:
    return date_is_in_window(transaction.date, start, end)


class Ledger:
    path: Path

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        strict: bool = True,
        contents: str | None = None,
        base_currency: str | None = None,
        extra_validations: Sequence[ValidationFn] | None = None,
    ) -> None:
        if (path is not None) == (contents is not None):
            raise ValueError('Exactly one of path or contents must be provided')
        self.path = Path(path) if path is not None else Path('<string>')
        self._is_strict = strict
        self._contents = contents
        self._base_currency = base_currency
        self._extra_validations = extra_validations

    @cached_property
    def _loaded(self) -> _Loaded:
        log_errors = None if self._is_strict else sys.stderr
        if self._contents is not None:
            directives, errors, options_map = loader.load_string(
                self._contents,
                log_errors=log_errors,
                extra_validations=self._extra_validations,
            )
        else:
            directives, errors, options_map = loader.load_file(
                self.path,
                log_errors=log_errors,
                extra_validations=self._extra_validations,
            )
        if errors and self._is_strict:
            raise LedgerLoadError(errors)
        return _Loaded(tuple(directives), tuple(errors), options_map)

    @cached_property
    def contents(self) -> str:
        if self._contents is not None:
            return self._contents
        return self.path.read_text()

    @property
    def directives(self) -> tuple[Directive, ...]:
        return self._loaded.directives

    @property
    def errors(self) -> tuple[LedgerError, ...]:
        return self._loaded.errors

    @property
    def options(self) -> Options:
        return self._loaded.options

    @cached_property
    def base_currency(self) -> str:
        if self._base_currency is not None:
            return self._base_currency
        operating = self.options.get('operating_currency')
        if operating:
            return str(operating[0])
        return 'USD'

    @cached_property
    def opens(self) -> list[Open]:
        return [d for d in self.directives if isinstance(d, Open)]

    @cached_property
    def commodities(self) -> list[Commodity]:
        return [d for d in self.directives if isinstance(d, Commodity)]

    def commodity_for(self, currency: str) -> Commodity:
        return next(c for c in self.commodities if c.currency == currency)

    @cached_property
    def prices(self) -> list[Price]:
        return [d for d in self.directives if isinstance(d, Price)]

    @cached_property
    def price_map(self) -> dict[str, dict[datetime.date, Price]]:
        result: dict[str, dict[datetime.date, Price]] = {}
        for price in self.prices:
            bucket = result.get(price.currency)
            if bucket is None:
                bucket = {}
                result[price.currency] = bucket
            bucket[price.date] = price
        return result

    @cached_property
    def _prices_by_currency(self) -> dict[str, list[Price]]:
        return {
            currency: list(prices.values())
            for currency, prices in self.price_map.items()
        }

    def prices_for_currency(self, currency: str) -> Sequence[Price]:
        return self._prices_by_currency[currency]

    def closest_price_for_date(
        self, currency: str, target_date: datetime.date,
    ) -> Price:
        if currency not in self.price_map:
            raise KeyError(f'Expected {currency} to be in {self.price_map.keys()}')
        prices = self.prices_for_currency(currency)
        i = bisect_right(prices, target_date, key=lambda p: p.date)
        if i >= len(prices) or (
            i != 0
            and abs(prices[i - 1].date - target_date)
            < abs(prices[i].date - target_date)
        ):
            return prices[i - 1]
        return prices[i]

    @cached_property
    def transactions(self) -> list[Transaction]:
        return [d for d in self.directives if isinstance(d, Transaction)]

    @cached_property
    def _account_index_data(self) -> _AccountIndex:
        name_to_index: dict[str, int] = {}
        index_to_name: list[str] = []
        account_currencies: dict[int, str] = {}

        def _ensure(name: str, currency: str | None = None) -> int:
            idx = name_to_index.get(name)
            if idx is None:
                idx = len(index_to_name)
                name_to_index[name] = idx
                index_to_name.append(name)
            if currency is not None and idx not in account_currencies:
                account_currencies[idx] = currency
            return idx

        for open_dir in self.opens:
            declared = open_dir.currencies[0] if open_dir.currencies else None
            _ensure(open_dir.account, declared)

        for txn in self.transactions:
            for posting in txn.postings:
                _ensure(posting.account, posting.units.currency)

        return _AccountIndex(
            name_to_index, tuple(index_to_name), account_currencies,
        )

    @property
    def accounts(self) -> tuple[str, ...]:
        return self._account_index_data.index_to_name

    @property
    def account_count(self) -> int:
        return len(self._account_index_data.index_to_name)

    def account_index(self, account: str) -> int:
        return self._account_index_data.name_to_index[account]

    def account_name(self, index: int) -> str:
        return self._account_index_data.index_to_name[index]

    def _resolve_account_index(self, account: str | int) -> int:
        if isinstance(account, int):
            return account
        return self._account_index_data.name_to_index[account]

    @cached_property
    def transactions_lite(self) -> list[TransactionLite]:
        name_to_index = self._account_index_data.name_to_index
        result: list[TransactionLite] = []
        for tx_index, txn in enumerate(self.transactions):
            postings: list[PostingLite] = []
            indices: set[int] = set()
            for posting in txn.postings:
                acct_index = name_to_index[posting.account]
                cost_num = (
                    float(posting.cost.number) if posting.cost is not None else None
                )
                postings.append(
                    PostingLite(
                        acct_index,
                        posting.account,
                        posting.units.currency,
                        float(posting.units.number),
                        cost_num,
                    ),
                )
                indices.add(acct_index)
            result.append(
                TransactionLite(
                    tx_index,
                    txn,
                    txn.date,
                    txn.flag,
                    txn.payee,
                    txn.narration,
                    txn.tags,
                    txn.links,
                    tuple(postings),
                    frozenset(indices),
                    txn.meta,
                ),
            )
        return result

    @cached_property
    def _postings_by_account_index(self) -> dict[int, list[tuple[int, Posting]]]:
        result: dict[int, list[tuple[int, Posting]]] = {}
        for txn in self.transactions_lite:
            for lite, posting in zip(
                txn.postings, txn.source.postings, strict=True,
            ):
                result.setdefault(lite.account_index, []).append(
                    (txn.transaction_index, posting),
                )
        return result

    def lots_for_account(
        self,
        account: str | int,
        through_transaction_index: int | None = None,
    ) -> tuple[Lot, ...]:
        acct_index = self._resolve_account_index(account)
        lots: dict[Cost, Decimal] = {}
        for tx_index, posting in self._postings_by_account_index.get(acct_index, ()):
            if (
                through_transaction_index is not None
                and tx_index > through_transaction_index
            ):
                break
            if posting.cost is not None:
                add_to_lots(lots, posting.units.number, posting.cost)
        return tuple(Lot(units, cost) for cost, units in lots.items())

    @cached_property
    def transactions_with_balances(self) -> list[tuple[TransactionLite, Balances]]:
        name_to_index = self._account_index_data.name_to_index
        base = self.base_currency
        builder: SnapshotBuilder[AccountBalance] = SnapshotBuilder(
            self.account_count, ZERO_BALANCE,
        )
        get_balance = builder.get
        set_balance = builder.set
        result: list[tuple[TransactionLite, Balances]] = []
        for txn in self.transactions_lite:
            for posting in txn.postings:
                idx = posting.account_index
                bal = get_balance(idx)
                units = bal.units + posting.units
                if posting.currency == base:
                    cb = bal.cost_basis + posting.units
                elif posting.cost is not None:
                    cb = bal.cost_basis + posting.units * posting.cost
                else:
                    cb = bal.cost_basis
                set_balance(idx, AccountBalance(units, cb))
            result.append((txn, Balances(builder.pages(), name_to_index)))
        return result

    @cached_property
    def transactions_with_values(self) -> list[TransactionWithValues]:
        items = self.transactions_with_balances
        name_to_index = self._account_index_data.name_to_index
        account_currencies = self._account_index_data.account_currencies
        base = self.base_currency

        price_history = _price_history(self.price_map, base)
        price_position: dict[str, int] = dict.fromkeys(price_history, 0)

        holders: dict[str, list[int]] = {}
        for idx, cur in account_currencies.items():
            if cur != base and cur in price_history:
                holders.setdefault(cur, []).append(idx)
        nonzero_holders: dict[str, set[int]] = {c: set() for c in holders}

        switches = _price_switches(price_history)
        next_switch = 0

        builder: SnapshotBuilder[float] = SnapshotBuilder(self.account_count, 0.0)
        result: list[TransactionWithValues] = []
        refresh: set[int] = set()

        for txn, balances in items:
            tx_date = txn.date
            refresh.clear()
            while (
                next_switch < len(switches) and switches[next_switch].date <= tx_date
            ):
                switch = switches[next_switch]
                price_position[switch.currency] = switch.position
                refresh.update(holders.get(switch.currency, ()))
                next_switch += 1
            refresh.update(txn.account_indices)

            for idx in refresh:
                cur = account_currencies.get(idx)
                if cur is None:
                    continue
                bal = balances.get_by_index(idx)
                if cur == base:
                    value = bal.units
                elif cur in price_history:
                    value = bal.units * price_history[cur].values[price_position[cur]]
                    tracked = nonzero_holders[cur]
                    if bal.units:
                        tracked.add(idx)
                    else:
                        tracked.discard(idx)
                else:
                    continue
                builder.set(idx, value)

            result.append(
                TransactionWithValues(
                    txn, balances, Values(builder.pages(), name_to_index), tx_date,
                ),
            )

        if items:
            anchor_txn, anchor_balances = items[-1]
            tail_dates = sorted({
                price_date
                for cur, tracked in nonzero_holders.items()
                if tracked
                for price_date in price_history[cur].dates
                if price_date > anchor_txn.date
            })
            for row_date in tail_dates:
                refresh.clear()
                for cur, tracked in nonzero_holders.items():
                    if not tracked:
                        continue
                    dates = price_history[cur].dates
                    pos = price_position[cur]
                    while pos + 1 < len(dates) and dates[pos + 1] <= row_date:
                        pos += 1
                    if pos != price_position[cur]:
                        price_position[cur] = pos
                        refresh.update(tracked)
                for idx in refresh:
                    cur = account_currencies[idx]
                    builder.set(
                        idx,
                        anchor_balances.get_by_index(idx).units
                        * price_history[cur].values[price_position[cur]],
                    )
                result.append(
                    TransactionWithValues(
                        anchor_txn,
                        anchor_balances,
                        Values(builder.pages(), name_to_index),
                        row_date,
                    ),
                )

        return result

    @cached_property
    def _transaction_positions_by_account_index(self) -> dict[int, list[int]]:
        result: dict[int, list[int]] = {}
        for pos, txn in enumerate(self.transactions_lite):
            for idx in txn.account_indices:
                result.setdefault(idx, []).append(pos)
        return result

    @cached_property
    def _value_positions_by_account_index(self) -> dict[int, list[int]]:
        result: dict[int, list[int]] = {}
        for pos, item in enumerate(self.transactions_with_values):
            if not item.is_price_only:
                for idx in item.transaction.account_indices:
                    result.setdefault(idx, []).append(pos)
        return result

    def transactions_lite_for_accounts(
        self, accounts: Iterable[str | int],
    ) -> Generator[TransactionLite]:
        indices = [self._resolve_account_index(a) for a in accounts]
        transactions = self.transactions_lite
        for pos in _positions_for_indices(
            self._transaction_positions_by_account_index, indices,
        ):
            yield transactions[pos]

    def transactions_for_accounts(
        self, accounts: Iterable[str | int],
    ) -> Generator[TransactionWithValues]:
        indices = [self._resolve_account_index(a) for a in accounts]
        items = self.transactions_with_values
        for pos in _positions_for_indices(
            self._value_positions_by_account_index, indices,
        ):
            yield items[pos]

    def balances(
        self,
        accounts: Iterable[str | int],
        start: datetime.date | None = None,
        end: datetime.date | None = None,
    ) -> Generator[BalanceForAccounts]:
        previous_cost = 0.0
        previous_value = 0.0
        starting_cost_and_value: tuple[float, float] | None = None
        account_indices = [self._resolve_account_index(a) for a in accounts]
        indices = frozenset(account_indices)

        for item in self.transactions_for_accounts(account_indices):
            cost = sum(
                bal.cost_basis for bal in item.balances.get_many(account_indices)
            )
            postings = [
                p for p in item.transaction.postings if p.account_index in indices
            ]
            currency = postings[0].currency
            units = sum(p.units for p in postings if p.currency == currency)
            total_value = sum(item.values.get_many(account_indices))

            if transaction_is_in_window(item.transaction, start, end):
                if starting_cost_and_value is None:
                    starting_cost_and_value = (previous_cost, previous_value)
                yield BalanceForAccounts(
                    item.transaction,
                    units,
                    currency,
                    cost - previous_cost,
                    cost - starting_cost_and_value[0],
                    total_value - starting_cost_and_value[1],
                )

            previous_cost = cost
            previous_value = total_value
