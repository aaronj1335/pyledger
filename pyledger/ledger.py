import datetime
import sys
from bisect import bisect_right
from collections.abc import Generator, Iterable, Mapping, Sequence
from decimal import Decimal
from functools import cached_property
from itertools import pairwise
from pathlib import Path
from typing import Any, NamedTuple

from . import loader
from .gc_pause import without_gc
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
    __slots__ = ('_default', '_hist_pos', '_hist_val', '_pages_cache', '_seq')

    def __init__(self, pages: tuple[tuple[T, ...], ...], default: T) -> None:
        self._pages_cache: tuple[tuple[T, ...], ...] | None = pages
        self._default: T = default
        self._hist_pos: list[list[int]] | None = None
        self._hist_val: list[list[T]] | None = None
        self._seq: int = 0

    def _to_pages(self) -> tuple[tuple[T, ...], ...]:
        pages = self._pages_cache
        if pages is not None:
            return pages
        hist_pos = self._hist_pos
        hist_val = self._hist_val
        if hist_pos is None or hist_val is None:
            return ()
        size = len(hist_pos)
        page_count = max((size + PAGE_MASK) >> PAGE_SHIFT, 1)
        default = self._default
        seq = self._seq
        br = bisect_right
        built: list[tuple[T, ...]] = []
        for p in range(page_count):
            base = p << PAGE_SHIFT
            items: list[T] = []
            for idx in range(base, base + PAGE_SIZE):
                if idx < size:
                    positions = hist_pos[idx]
                    if positions:
                        pos = br(positions, seq) - 1
                        if pos >= 0:
                            items.append(hist_val[idx][pos])
                            continue
                items.append(default)
            built.append(tuple(items))
        pages = tuple(built)
        self._pages_cache = pages
        return pages

    @property
    def _pages(self) -> tuple[tuple[T, ...], ...]:
        return self._to_pages()

    def get_by_index(self, index: int) -> T:
        pages = self._pages_cache
        if pages is not None:
            page_index = index >> PAGE_SHIFT
            if page_index >= len(pages):
                return self._default
            return pages[page_index][index & PAGE_MASK]
        hist_pos = self._hist_pos
        hist_val = self._hist_val
        if hist_pos is None or hist_val is None or index < 0 or index >= len(hist_pos):
            return self._default
        positions = hist_pos[index]
        if not positions:
            return self._default
        pos = bisect_right(positions, self._seq) - 1
        if pos < 0:
            return self._default
        return hist_val[index][pos]

    def get_many(self, indices: Sequence[int]) -> list[T]:
        pages = self._pages_cache
        if pages is not None:
            page_count = len(pages)
            default = self._default
            return [
                pages[index >> PAGE_SHIFT][index & PAGE_MASK]
                if index >> PAGE_SHIFT < page_count
                else default
                for index in indices
            ]
        hist_pos = self._hist_pos
        hist_val = self._hist_val
        default = self._default
        if hist_pos is None or hist_val is None:
            return [default] * len(indices)
        size = len(hist_pos)
        seq = self._seq
        br = bisect_right
        out: list[T] = []
        for index in indices:
            if 0 <= index < size:
                positions = hist_pos[index]
                if positions:
                    pos = br(positions, seq) - 1
                    if pos >= 0:
                        out.append(hist_val[index][pos])
                        continue
            out.append(default)
        return out

    def __eq__(self, other: object) -> bool:
        if type(other) is type(self):
            if (
                self._pages_cache is None
                and other._pages_cache is None  # type: ignore[attr-defined]
                and self._hist_pos is other._hist_pos  # type: ignore[attr-defined]
                and self._hist_val is other._hist_val  # type: ignore[attr-defined]
                and self._seq == other._seq  # type: ignore[attr-defined]
            ):
                return True
            return self._to_pages() == other._to_pages()  # type: ignore[attr-defined]
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self._to_pages())


class Balances(PagedSnapshot[AccountBalance]):
    __slots__ = ('_account_indices',)

    def __init__(
        self,
        pages: tuple[tuple[AccountBalance, ...], ...],
        account_indices: Mapping[str, int] | None = None,
    ) -> None:
        super().__init__(pages, ZERO_BALANCE)
        self._account_indices = account_indices

    @classmethod
    def from_history(
        cls,
        hist_pos: list[list[int]],
        hist_val: list[list[AccountBalance]],
        seq: int,
        account_indices: Mapping[str, int] | None,
    ) -> Balances:
        self = object.__new__(cls)
        self._pages_cache = None
        self._default = ZERO_BALANCE
        self._hist_pos = hist_pos
        self._hist_val = hist_val
        self._seq = seq
        self._account_indices = account_indices
        return self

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

    @classmethod
    def from_history(
        cls,
        hist_pos: list[list[int]],
        hist_val: list[list[float]],
        seq: int,
        account_indices: Mapping[str, int] | None,
    ) -> Values:
        self = object.__new__(cls)
        self._pages_cache = None
        self._default = 0.0
        self._hist_pos = hist_pos
        self._hist_val = hist_val
        self._seq = seq
        self._account_indices = account_indices
        return self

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


class _BalanceHistory(NamedTuple):
    hist_pos: list[list[int]]
    hist_val: list[list[AccountBalance]]
    items: list[tuple[TransactionLite, Balances]]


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
        open_type = Open
        return [d for d in self.directives if type(d) is open_type]

    @cached_property
    def commodities(self) -> list[Commodity]:
        com_type = Commodity
        return [d for d in self.directives if type(d) is com_type]

    def commodity_for(self, currency: str) -> Commodity:
        return next(c for c in self.commodities if c.currency == currency)

    @cached_property
    def prices(self) -> list[Price]:
        price_type = Price
        return [d for d in self.directives if type(d) is price_type]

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

    @cached_property
    def _price_dates_by_currency(self) -> dict[str, list[datetime.date]]:
        return {
            currency: list(prices)
            for currency, prices in self.price_map.items()
        }

    def prices_for_currency(self, currency: str) -> Sequence[Price]:
        return self._prices_by_currency[currency]

    def closest_price_for_date(
        self, currency: str, target_date: datetime.date,
    ) -> Price:
        dates = self._price_dates_by_currency.get(currency)
        if dates is None:
            raise KeyError(f'Expected {currency} to be in {self.price_map.keys()}')
        prices = self._prices_by_currency[currency]
        i = bisect_right(dates, target_date)
        if i >= len(prices) or (
            i != 0
            and abs(dates[i - 1] - target_date)
            < abs(dates[i] - target_date)
        ):
            return prices[i - 1]
        return prices[i]

    @cached_property
    def transactions(self) -> list[Transaction]:
        txn_type = Transaction
        return [d for d in self.directives if type(d) is txn_type]

    @cached_property
    @without_gc
    def _account_index_data(self) -> _AccountIndex:
        name_to_index: dict[str, int] = {}
        index_to_name: list[str] = []
        account_currencies: dict[int, str] = {}
        n2i_get = name_to_index.get
        i2n_append = index_to_name.append

        for open_dir in self.opens:
            name = open_dir[2]
            idx = n2i_get(name)
            if idx is None:
                idx = len(index_to_name)
                name_to_index[name] = idx
                i2n_append(name)
            currencies = open_dir[3]
            if currencies and idx not in account_currencies:
                account_currencies[idx] = currencies[0]

        for txn in self.transactions:
            for posting in txn[7]:
                name = posting[0]
                idx = n2i_get(name)
                if idx is None:
                    idx = len(index_to_name)
                    name_to_index[name] = idx
                    i2n_append(name)
                if idx not in account_currencies:
                    account_currencies[idx] = posting[1][1]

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
    @without_gc
    def transactions_lite(self) -> list[TransactionLite]:
        name_to_index = self._account_index_data.name_to_index
        result: list[TransactionLite] = []
        res_append = result.append
        tuple_new: Any = tuple.__new__
        pl_type = PostingLite
        tl_type = TransactionLite
        to_float = float
        fset = frozenset

        for tx_index, txn in enumerate(self.transactions):
            t_postings = txn[7]
            if len(t_postings) == 2:
                p0 = t_postings[0]
                a0 = p0[0]
                i0 = name_to_index[a0]
                u0 = p0[1]
                c0 = p0[2]
                pl0 = tuple_new(
                    pl_type,
                    (
                        i0,
                        a0,
                        u0[1],
                        to_float(u0[0]),
                        to_float(c0[0]) if c0 is not None else None,
                    ),
                )
                p1 = t_postings[1]
                a1 = p1[0]
                i1 = name_to_index[a1]
                u1 = p1[1]
                c1 = p1[2]
                pl1 = tuple_new(
                    pl_type,
                    (
                        i1,
                        a1,
                        u1[1],
                        to_float(u1[0]),
                        to_float(c1[0]) if c1 is not None else None,
                    ),
                )
                postings_tup: tuple[PostingLite, ...] = (pl0, pl1)
                acct_fset = fset((i0, i1))
            else:
                postings: list[PostingLite] = []
                idx_list: list[int] = []
                for posting in t_postings:
                    acct = posting[0]
                    acct_index = name_to_index[acct]
                    units = posting[1]
                    cost = posting[2]
                    postings.append(
                        tuple_new(
                            pl_type,
                            (
                                acct_index,
                                acct,
                                units[1],
                                to_float(units[0]),
                                to_float(cost[0]) if cost is not None else None,
                            ),
                        ),
                    )
                    idx_list.append(acct_index)
                postings_tup = tuple(postings)
                acct_fset = fset(idx_list)
            res_append(
                tuple_new(
                    tl_type,
                    (
                        tx_index,
                        txn,
                        txn[1],
                        txn[2],
                        txn[3],
                        txn[4],
                        txn[5],
                        txn[6],
                        postings_tup,
                        acct_fset,
                        txn[0],
                    ),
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
    @without_gc
    def _balance_history(self) -> _BalanceHistory:
        name_to_index = self._account_index_data.name_to_index
        base = self.base_currency
        n = self.account_count
        cur_units = [0.0] * n
        cur_cb = [0.0] * n
        hist_pos: list[list[int]] = [[] for _ in range(n)]
        hist_val: list[list[AccountBalance]] = [[] for _ in range(n)]
        tuple_new: Any = tuple.__new__
        ab_type = AccountBalance
        make_bal = Balances.from_history
        result: list[tuple[TransactionLite, Balances]] = []
        res_append = result.append

        for seq, txn in enumerate(self.transactions_lite):
            for posting in txn[8]:
                idx = posting[0]
                p_units = posting[3]
                u = cur_units[idx] + p_units
                cur_units[idx] = u
                if posting[2] == base:
                    cb = cur_cb[idx] + p_units
                    cur_cb[idx] = cb
                elif posting[4] is not None:
                    cb = cur_cb[idx] + p_units * posting[4]
                    cur_cb[idx] = cb
                else:
                    cb = cur_cb[idx]
                bal = tuple_new(ab_type, (u, cb))
                hp = hist_pos[idx]
                if hp and hp[-1] == seq:
                    hist_val[idx][-1] = bal
                else:
                    hp.append(seq)
                    hist_val[idx].append(bal)
            res_append((txn, make_bal(hist_pos, hist_val, seq, name_to_index)))

        return _BalanceHistory(hist_pos, hist_val, result)

    @property
    def transactions_with_balances(self) -> list[tuple[TransactionLite, Balances]]:
        return self._balance_history.items

    @cached_property
    @without_gc
    def transactions_with_values(self) -> list[TransactionWithValues]:
        bal_pos, bal_val, items = self._balance_history
        name_to_index = self._account_index_data.name_to_index
        account_currencies = self._account_index_data.account_currencies
        base = self.base_currency
        n = self.account_count

        price_history = _price_history(self.price_map, base)
        make_val = Values.from_history
        tuple_new: Any = tuple.__new__
        twv_type = TransactionWithValues

        val_pos: list[list[int]] = [
            bal_pos[i] if account_currencies.get(i) == base else []
            for i in range(n)
        ]
        val_val: list[list[float]] = [
            [b[0] for b in bal_val[i]] if account_currencies.get(i) == base else []
            for i in range(n)
        ]

        if not price_history:
            return [
                tuple_new(
                    twv_type,
                    (
                        txn,
                        balances,
                        make_val(val_pos, val_val, seq, name_to_index),
                        txn[2],
                    ),
                )
                for seq, (txn, balances) in enumerate(items)
            ]

        price_position: dict[str, int] = dict.fromkeys(price_history, 0)
        priced_cur_by_idx: dict[int, str] = {}
        nonzero_holders: dict[str, set[int]] = {}
        for idx, cur in account_currencies.items():
            if cur != base and cur in price_history:
                priced_cur_by_idx[idx] = cur
                if cur not in nonzero_holders:
                    nonzero_holders[cur] = set()

        switches = _price_switches(price_history)
        n_switches = len(switches)
        next_switch = 0

        result: list[TransactionWithValues] = []
        res_append = result.append
        refresh: set[int] = set()
        priced_get = priced_cur_by_idx.get

        for seq, (txn, balances) in enumerate(items):
            tx_date = txn[2]
            has_refresh = False
            while next_switch < n_switches and switches[next_switch][0] <= tx_date:
                switch = switches[next_switch]
                scur = switch[1]
                price_position[scur] = switch[2]
                tracked_sw = nonzero_holders.get(scur)
                if tracked_sw:
                    if not has_refresh:
                        refresh.clear()
                        has_refresh = True
                    refresh.update(tracked_sw)
                next_switch += 1

            for idx in txn[9]:
                if idx in priced_cur_by_idx:
                    if not has_refresh:
                        refresh.clear()
                        has_refresh = True
                    refresh.add(idx)

            if has_refresh:
                for idx in refresh:
                    cur = priced_get(idx)
                    if cur is None:
                        continue
                    units = balances.get_by_index(idx)[0]
                    value = units * price_history[cur][1][price_position[cur]]
                    tracked = nonzero_holders[cur]
                    if units:
                        tracked.add(idx)
                    else:
                        tracked.discard(idx)
                    val_pos[idx].append(seq)
                    val_val[idx].append(value)

            res_append(
                tuple_new(
                    twv_type,
                    (
                        txn,
                        balances,
                        make_val(val_pos, val_val, seq, name_to_index),
                        tx_date,
                    ),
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
            base_seq = len(items)
            for offset, row_date in enumerate(tail_dates):
                row_seq = base_seq + offset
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
                    cur = priced_cur_by_idx[idx]
                    val_pos[idx].append(row_seq)
                    val_val[idx].append(
                        anchor_balances.get_by_index(idx)[0]
                        * price_history[cur][1][price_position[cur]],
                    )
                res_append(
                    tuple_new(
                        twv_type,
                        (
                            anchor_txn,
                            anchor_balances,
                            make_val(val_pos, val_val, row_seq, name_to_index),
                            row_date,
                        ),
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
