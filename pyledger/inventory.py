import collections
import datetime
import enum
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from decimal import Decimal
from typing import Any, cast

from .display_context import DEFAULT_FORMATTER, DisplayFormatter
from .number import ZERO
from .types import (
    Amount,
    AnyPosting,
    Cost,
    IncompleteAmount,
    Position,
    Posting,
    RawPosting,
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
    tuple_new: Any = tuple.__new__
    t = type(pos)
    if t is Posting or t is RawPosting:
        p: Any = pos
        units = p[1]
        if type(units) is not Amount:
            raise TypeError(f'Expected Amount units, got {units!r}')
        cost = p[2]
        if type(cost) is Cost:
            return tuple_new(Amount, (cost[0] * units[0], cost[1]))
        price = p[3]
        if type(price) is Amount:
            return tuple_new(Amount, (price[0] * units[0], price[1]))
        return units
    if t is Position:
        p = pos
        units = p[0]
        if type(units) is not Amount:
            raise TypeError(f'Expected Amount units, got {units!r}')
        cost = p[1]
        if type(cost) is Cost:
            return tuple_new(Amount, (cost[0] * units[0], cost[1]))
        return units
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
    __slots__ = ('_fifo_valid', '_last_date', '_positions', '_signs')

    def __init__(
        self,
        positions: Iterable[Position] | Inventory | None = None,
    ) -> None:
        self._positions: _InventoryDict = {}
        self._signs: dict[str, list[int]] | None = None
        self._fifo_valid: bool = True
        self._last_date: datetime.date | None = None
        if positions is not None:
            if isinstance(positions, Inventory):
                self._positions = positions.as_dict()
                self._fifo_valid, self._last_date = positions.fifo_state()
            else:
                for pos in positions:
                    self.add_position(pos)

    @classmethod
    def from_dict(cls, mapping: _InventoryDict) -> Inventory:
        inv = cls()
        inv._positions = mapping.copy()
        inv._fifo_valid = False
        return inv

    def as_dict(self) -> _InventoryDict:
        return self._positions.copy()

    def fifo_state(self) -> tuple[bool, datetime.date | None]:
        return self._fifo_valid, self._last_date

    def __len__(self) -> int:
        return len(self._positions)

    def __iter__(self) -> Iterator[Position]:
        return iter(self._positions.values())

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Inventory):
            return self._positions == other._positions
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
        zero = ZERO
        rnum = ramount[0]
        if rnum == zero:
            return False
        rcur = ramount[1]
        rneg = rnum < zero
        signs = self._signs
        if signs is not None:
            counts = signs.get(rcur)
            if counts is None:
                return False
            return counts[0] > 0 if rneg else counts[1] > 0
        positions = self._positions
        if len(positions) > 4:
            signs = {}
            for pos in positions.values():
                u = pos[0]
                c = u[1]
                cnt = signs.get(c)
                if cnt is None:
                    signs[c] = [1, 0] if u[0] >= zero else [0, 1]
                elif u[0] >= zero:
                    cnt[0] += 1
                else:
                    cnt[1] += 1
            self._signs = signs
            counts = signs.get(rcur)
            if counts is None:
                return False
            return counts[0] > 0 if rneg else counts[1] > 0
        for pos in positions.values():
            units = pos[0]
            if units[1] == rcur and (units[0] < zero) != rneg:
                return True
        return False

    def reduce_fifo(
        self,
        units_number: Decimal,
        units_currency: str,
        cost_number: Decimal | None,
        spec_currency: str | None,
        spec_date: datetime.date | None,
        spec_label: str | None,
    ) -> list[tuple[Amount, Cost]] | None:
        if not self._fifo_valid:
            return None
        zero = ZERO
        rneg = units_number < zero
        remaining = -units_number if rneg else units_number
        result: list[tuple[Amount, Cost]] = []
        tuple_new: Any = tuple.__new__
        amt_type = Amount
        for pos in self._positions.values():
            p_units = pos[0]
            if units_currency and p_units[1] != units_currency:
                continue
            p_cost = pos[1]
            if p_cost is None:
                continue
            if cost_number is not None and p_cost[0] != cost_number:
                continue
            if spec_currency is not None and p_cost[1] != spec_currency:
                continue
            if spec_date and p_cost[2] != spec_date:
                continue
            if spec_label and p_cost[3] != spec_label:
                continue
            p_num = p_units[0]
            if (p_num < zero) == rneg:
                continue
            abs_pos = -p_num if p_num < zero else p_num
            size = min(abs_pos, remaining)
            red_num = -size if rneg else size
            result.append((tuple_new(amt_type, (red_num, p_units[1])), p_cost))
            remaining -= size
            if remaining <= zero:
                return result
        return None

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
        zero = ZERO
        cur = units[1]
        u_num = units[0]
        key = (cur, cost)
        positions = self._positions
        pos = positions.get(key)
        tuple_new: Any = tuple.__new__
        if pos is not None:
            old_num = pos[0][0]
            old_nonneg = old_num >= zero
            booking = (
                MatchResult.AUGMENTED
                if old_nonneg == (u_num >= zero)
                else MatchResult.REDUCED
            )
            number = old_num + u_num
            signs = self._signs
            if number == zero:
                del positions[key]
                if signs is not None:
                    counts = signs[cur]
                    counts[0 if old_nonneg else 1] -= 1
            else:
                positions[key] = tuple_new(
                    Position, (tuple_new(Amount, (number, cur)), cost),
                )
                if signs is not None:
                    new_nonneg = number >= zero
                    if new_nonneg != old_nonneg:
                        counts = signs[cur]
                        if new_nonneg:
                            counts[0] += 1
                            counts[1] -= 1
                        else:
                            counts[0] -= 1
                            counts[1] += 1
        elif u_num == zero:
            booking = MatchResult.IGNORED
        else:
            positions[key] = tuple_new(Position, (units, cost))
            booking = MatchResult.CREATED
            signs = self._signs
            if signs is not None:
                counts = signs.get(cur)
                if counts is None:
                    signs[cur] = [1, 0] if u_num >= zero else [0, 1]
                else:
                    counts[0 if u_num >= zero else 1] += 1
            if cost is not None and self._fifo_valid:
                cdate = cost[2]
                eff_date = datetime.date.min if cdate is None else cdate
                last = self._last_date
                if last is None or eff_date >= last:
                    self._last_date = eff_date
                else:
                    self._fifo_valid = False
        return pos, booking

    def add_position(
        self,
        position: Position | AnyPosting,
    ) -> tuple[Position | None, MatchResult]:
        t = type(position)
        if t is Posting or t is RawPosting:
            p: Any = position
            units = p[1]
            cost = p[2]
        elif t is Position:
            p = position
            units = p[0]
            cost = p[1]
        else:
            units = position.units
            cost = position.cost
        if type(units) is not Amount and not isinstance(units, Amount):
            raise TypeError(f'Expected Amount units, got {units!r}')
        if cost is not None and type(cost) is not Cost and not isinstance(cost, Cost):
            raise TypeError(f'Expected Cost or None, got {cost!r}')
        return self.add_amount(units, cost)

    def add_inventory(self, other: Inventory) -> Inventory:
        if self.is_empty():
            self._positions.update(other._positions)
            self._signs = None
            self._fifo_valid = other._fifo_valid
            self._last_date = other._last_date
        else:
            for pos in other._positions.values():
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
