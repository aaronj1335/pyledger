import collections
import datetime
from collections.abc import Iterable, Iterator, Mapping, Sequence
from decimal import Decimal
from typing import Any

from .inventory import Inventory, get_weight
from .number import ONE, ZERO, D
from .types import (
    Amount,
    AnyPosting,
    Cost,
    CostSpec,
    Directive,
    Options,
    Posting,
    Transaction,
)

MAXIMUM_TOLERANCE = D('0.5')
MAX_TOLERANCE_DIGITS = 5

AUTOMATIC_META = '__automatic__'
AUTOMATIC_RESIDUAL = '__residual__'
AUTOMATIC_TOLERANCES = '__tolerances__'


class ImmutableDictWithDefault(Mapping[str, Decimal]):
    __slots__ = ('_data', 'default')

    def __init__(
        self,
        mapping: dict[str, Decimal] | None = None,
        default: Decimal = ZERO,
    ) -> None:
        self._data: dict[str, Decimal] = mapping if mapping is not None else {}
        self.default: Decimal = default

    def __getitem__(self, key: str) -> Decimal:
        return self._data.get(key, self.default)

    def __iter__(self) -> Iterator[str]:
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)

    def get(self, key: str, default: Any = None) -> Any:
        if key in self._data:
            return self._data[key]
        return self.default if default is None else default

    def __repr__(self) -> str:
        return repr(self._data)


def is_tolerance_user_specified(tolerance: Decimal) -> bool:
    return len(tolerance.as_tuple().digits) < MAX_TOLERANCE_DIGITS


def has_nontrivial_balance(posting: AnyPosting) -> bool:
    return bool(posting.cost or posting.price)


def compute_residual(postings: Iterable[AnyPosting]) -> Inventory:
    inv = Inventory()
    for posting in postings:
        if posting.meta and posting.meta.get(AUTOMATIC_RESIDUAL, False):
            continue
        inv.add_amount(get_weight(posting))
    return inv


_COMMON_USD_TOL_DEFAULT = ImmutableDictWithDefault({'USD': D('0.005')}, default=ZERO)


def infer_tolerances(
    postings: Sequence[AnyPosting],
    options_map: Options,
    use_cost: bool | None = None,
    mode: str = 'max',
) -> ImmutableDictWithDefault:
    assert mode in {'max', 'min'}
    agg = max if mode == 'max' else min

    if use_cost is None:
        use_cost = bool(options_map['infer_tolerance_from_cost'])

    tolerance_multiplier: Decimal = options_map['tolerance_multiplier']
    default_tolerances: dict[str, Decimal] = options_map['inferred_tolerance_default']

    tolerances: dict[str, Decimal] = {}
    if default_tolerances:
        seen_currencies: set[str] = set()
        for posting in postings:
            if posting.units is not None and isinstance(posting.units.currency, str):
                seen_currencies.add(posting.units.currency)
            if posting.cost is not None and isinstance(posting.cost.currency, str):
                seen_currencies.add(posting.cost.currency)
            if posting.price is not None and isinstance(posting.price.currency, str):
                seen_currencies.add(posting.price.currency)
        tolerances.update(
            {
                cur: tol
                for cur, tol in default_tolerances.items()
                if cur == '*' or cur in seen_currencies
            },
        )

    cost_tolerances: dict[str, Decimal] | None = (
        collections.defaultdict(D) if use_cost else None
    )

    for posting in postings:
        if posting.meta and AUTOMATIC_META in posting.meta:
            continue
        units = posting.units
        if not isinstance(units, Amount):
            continue
        expo = units.number.as_tuple().exponent
        if not isinstance(expo, int) or expo >= 0:
            continue

        currency = units.currency
        tolerance = ONE.scaleb(expo) * tolerance_multiplier
        existing = tolerances.get(currency)
        tolerances[currency] = (
            tolerance if existing is None else agg(tolerance, existing)
        )

        if cost_tolerances is None:
            continue

        cost = posting.cost
        if cost is not None:
            if isinstance(cost, Cost):
                cost_tol = min(tolerance * cost.number, MAXIMUM_TOLERANCE)
                cost_tolerances[cost.currency] += cost_tol
            elif isinstance(cost, CostSpec) and isinstance(cost.currency, str):
                cost_tol = MAXIMUM_TOLERANCE
                for cost_number in (cost.number_total, cost.number_per):
                    if isinstance(cost_number, Decimal):
                        cost_tol = min(tolerance * cost_number, cost_tol)
                cost_tolerances[cost.currency] += cost_tol

        price = posting.price
        if isinstance(price, Amount):
            price_tol = min(tolerance * price.number, MAXIMUM_TOLERANCE)
            cost_tolerances[price.currency] += price_tol

    if cost_tolerances:
        for currency, tolerance in cost_tolerances.items():
            existing = tolerances.get(currency)
            tolerances[currency] = (
                tolerance if existing is None else agg(tolerance, existing)
            )

    default = tolerances.pop('*', ZERO)
    return ImmutableDictWithDefault(tolerances, default=default)


def quantize_with_tolerance(
    tolerances: Mapping[str, Decimal],
    currency: str,
    number: Decimal,
) -> Decimal:
    tolerance = tolerances.get(currency)
    if tolerance:
        quantum = (tolerance * 2).normalize()
        if is_tolerance_user_specified(quantum):
            number = number.quantize(quantum)
    return number


def get_residual_postings(
    residual: Inventory,
    account_rounding: str,
) -> list[Posting]:
    meta = {AUTOMATIC_META: True, AUTOMATIC_RESIDUAL: True}
    return [
        Posting(account_rounding, -pos.units, pos.cost, None, None, meta.copy())
        for pos in residual.get_positions()
    ]


def fill_residual_posting(
    entry: Transaction,
    account_rounding: str,
) -> Transaction:
    residual = compute_residual(entry.postings)
    if not residual.is_empty():
        new_postings = list(entry.postings)
        new_postings.extend(get_residual_postings(residual, account_rounding))
        entry = entry._replace(postings=new_postings)
    return entry


def compute_entries_balance(
    entries: Sequence[Directive],
    prefix: str | None = None,
    date: datetime.date | None = None,
) -> Inventory:
    total_balance = Inventory()
    for entry in entries:
        if date is not None and entry.date >= date:
            break
        if isinstance(entry, Transaction):
            for posting in entry.postings:
                if prefix is None or posting.account.startswith(prefix):
                    total_balance.add_position(posting)
    return total_balance
