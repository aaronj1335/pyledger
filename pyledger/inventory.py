import collections
import datetime
import enum
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from decimal import Decimal
from typing import cast

from .display_context import DEFAULT_FORMATTER, DisplayFormatter
from .number import ZERO, same_sign
from .types import (
    Amount,
    AnyPosting,
    Cost,
    IncompleteAmount,
    Position,
)


def get_units(pos: Position | AnyPosting) -> Amount:
    if not isinstance(pos.units, Amount):
        raise TypeError(f'Expected Amount units, got {pos.units!r}')
    return pos.units


def get_cost(pos: Position | AnyPosting) -> Amount:
    if not isinstance(pos.units, Amount):
        raise TypeError(f'Expected Amount units, got {pos.units!r}')
    cost = pos.cost
    if isinstance(cost, Cost):
        return Amount(cost.number * pos.units.number, cost.currency)
    return pos.units


def get_weight(pos: Position | AnyPosting) -> Amount:
    units = pos.units
    if not isinstance(units, Amount):
        raise TypeError(f'Expected Amount units, got {units!r}')
    cost = pos.cost
    if isinstance(cost, Cost):
        return Amount(cost.number * units.number, cost.currency)
    if not isinstance(pos, Position):
        price = pos.price
        if isinstance(price, Amount):
            return Amount(price.number * units.number, price.currency)
    return units


def get_weight_incomplete(pos: Position | AnyPosting) -> Amount | IncompleteAmount:
    units = pos.units
    if not isinstance(units, Amount):
        return IncompleteAmount(None, None)
    cost = pos.cost
    if isinstance(cost, Cost):
        return Amount(cost.number * units.number, cost.currency)
    if not isinstance(pos, Position):
        price = pos.price
        if isinstance(price, Amount):
            return Amount(price.number * units.number, price.currency)
        if isinstance(price, IncompleteAmount):
            return IncompleteAmount(None, price.currency)
    return units


class MatchResult(enum.Enum):
    CREATED = 1
    REDUCED = 2
    AUGMENTED = 3
    IGNORED = 4


_INVENTORY_SPLIT_RE = re.compile(
    r'([-+]?[0-9,.]+\s+[A-Z]+\s*(?:\{[^}]*\})?)\s*,?\s*',
)

_InventoryDict = dict[tuple[str, Cost | None], Position]


class Inventory:
    __slots__ = ('_positions',)

    def __init__(
        self,
        positions: Iterable[Position] | Inventory | None = None,
    ) -> None:
        self._positions: _InventoryDict = {}
        if isinstance(positions, Inventory):
            self._positions = positions.as_dict()
        elif positions is not None:
            for pos in positions:
                self.add_position(pos)

    @classmethod
    def from_dict(cls, mapping: _InventoryDict) -> Inventory:
        inv = cls()
        inv._positions = mapping.copy()
        return inv

    def as_dict(self) -> _InventoryDict:
        return self._positions.copy()

    def __len__(self) -> int:
        return len(self._positions)

    def __iter__(self) -> Iterator[Position]:
        return iter(self._positions.values())

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Inventory):
            return self._positions == other.as_dict()
        return NotImplemented

    __hash__ = None  # type: ignore[assignment]

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, Inventory):
            return NotImplemented
        return sorted(self._positions.values()) < sorted(other.get_positions())

    def to_string(
        self,
        dformat: DisplayFormatter = DEFAULT_FORMATTER,
        parens: bool = True,
    ) -> str:
        inner = ', '.join(
            pos.to_string(dformat) for pos in sorted(self._positions.values())
        )
        return f'({inner})' if parens else inner

    def __str__(self) -> str:
        return self.to_string()

    def __repr__(self) -> str:
        return self.to_string()

    def is_empty(self) -> bool:
        return len(self._positions) == 0

    def __bool__(self) -> bool:
        raise NotImplementedError('Use explicit is_empty() method instead.')

    def __copy__(self) -> Inventory:
        return Inventory(self)

    def is_small(self, tolerances: Decimal | Mapping[str, Decimal]) -> bool:
        if isinstance(tolerances, Mapping):
            for pos in self._positions.values():
                tolerance = tolerances.get(pos.units.currency, ZERO)
                if abs(pos.units.number) > tolerance:
                    return False
            return True
        return not any(
            abs(pos.units.number) > tolerances for pos in self._positions.values()
        )

    def is_mixed(self) -> bool:
        signs_map: dict[str, bool] = {}
        for pos in self._positions.values():
            sign = pos.units.number >= ZERO
            prev_sign = signs_map.setdefault(pos.units.currency, sign)
            if sign != prev_sign:
                return True
        return False

    def is_reduced_by(self, ramount: Amount) -> bool:
        if ramount.number == ZERO:
            return False
        for pos in self._positions.values():
            units = pos.units
            if ramount.currency == units.currency and not same_sign(
                ramount.number, units.number,
            ):
                return True
        return False

    def __neg__(self) -> Inventory:
        return Inventory.from_dict({key: -pos for key, pos in self._positions.items()})

    def __abs__(self) -> Inventory:
        return Inventory.from_dict(
            {key: abs(pos) for key, pos in self._positions.items()},
        )

    def __mul__(self, scalar: Decimal) -> Inventory:
        return Inventory.from_dict(
            {key: pos * scalar for key, pos in self._positions.items()},
        )

    def currencies(self) -> set[str]:
        return {currency for currency, _ in self._positions}

    def cost_currencies(self) -> set[str]:
        return {cost.currency for _, cost in self._positions if cost is not None}

    def currency_pairs(self) -> set[tuple[str, str | None]]:
        return {pos.currency_pair() for pos in self._positions.values()}

    def get_positions(self) -> list[Position]:
        return list(self._positions.values())

    def get_only_position(self) -> Position | None:
        if len(self._positions) > 1:
            raise AssertionError(
                f'Inventory has more than one expected position: {self}',
            )
        if len(self._positions) == 1:
            return next(iter(self._positions.values()))
        return None

    def get_currency_units(self, currency: str) -> Amount:
        total = ZERO
        for pos in self._positions.values():
            if pos.units.currency == currency:
                total += pos.units.number
        return Amount(total, currency)

    def split(self) -> dict[str, Inventory]:
        result: dict[str, Inventory] = collections.defaultdict(Inventory)
        for pos in self._positions.values():
            result[pos.units.currency].add_position(pos)
        return dict(result)

    def reduce(
        self,
        reducer: Callable[..., Amount],
        *args: object,
    ) -> Inventory:
        result = Inventory()
        for pos in self._positions.values():
            result.add_amount(reducer(pos, *args))
        return result

    def average(self) -> Inventory:
        groups: dict[tuple[str, str | None], list[Position]] = collections.defaultdict(
            list,
        )
        for pos in self._positions.values():
            key = (pos.units.currency, pos.cost.currency if pos.cost else None)
            groups[key].append(pos)

        avg = Inventory()
        for (currency, cost_currency), positions in groups.items():
            total_units = sum((p.units.number for p in positions), ZERO)
            if total_units == ZERO:
                continue
            units_amount = Amount(total_units, currency)
            if cost_currency is not None:
                total_cost = sum((get_cost(p).number for p in positions), ZERO)
                cost_number = total_cost / total_units
                min_date: datetime.date | None = None
                for pos in positions:
                    pos_date = pos.cost.date if pos.cost else None
                    if pos_date is not None:
                        min_date = (
                            pos_date if min_date is None else min(min_date, pos_date)
                        )
                cost: Cost | None = Cost(
                    cost_number, cost_currency, cast('datetime.date', min_date), None,
                )
            else:
                cost = None
            avg.add_amount(units_amount, cost)
        return avg

    def add_amount(
        self,
        units: Amount,
        cost: Cost | None = None,
    ) -> tuple[Position | None, MatchResult]:
        key = (units.currency, cost)
        pos = self._positions.get(key)
        if pos is not None:
            booking = (
                MatchResult.REDUCED
                if not same_sign(pos.units.number, units.number)
                else MatchResult.AUGMENTED
            )
            number = pos.units.number + units.number
            if number == ZERO:
                del self._positions[key]
            else:
                self._positions[key] = Position(Amount(number, units.currency), cost)
        elif units.number == ZERO:
            booking = MatchResult.IGNORED
        else:
            self._positions[key] = Position(units, cost)
            booking = MatchResult.CREATED
        return pos, booking

    def add_position(
        self,
        position: Position | AnyPosting,
    ) -> tuple[Position | None, MatchResult]:
        if not isinstance(position.units, Amount):
            raise TypeError(f'Expected Amount units, got {position.units!r}')
        if position.cost is not None and not isinstance(position.cost, Cost):
            raise TypeError(f'Expected Cost or None, got {position.cost!r}')
        return self.add_amount(position.units, position.cost)

    def add_inventory(self, other: Inventory) -> Inventory:
        if self.is_empty():
            self._positions.update(other.as_dict())
        else:
            for pos in other.get_positions():
                self.add_position(pos)
        return self

    def __add__(self, other: Inventory) -> Inventory:
        new_inv = self.__copy__()
        new_inv.add_inventory(other)
        return new_inv

    __iadd__ = add_inventory

    @staticmethod
    def from_string(string: str) -> Inventory:
        inv = Inventory()
        for position_str in _INVENTORY_SPLIT_RE.split(string)[1::2]:
            inv.add_position(Position.from_string(position_str))
        return inv
