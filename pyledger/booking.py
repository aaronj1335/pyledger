import collections
import datetime
import enum
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from typing import Any, NamedTuple

from . import interpolate
from .inventory import Inventory
from .number import MISSING, ONE, ZERO
from .types import (
    AmbiguousMatchError,
    Amount,
    AnyPosting,
    Booking,
    BookingError,
    CategorizationError,
    Cost,
    CostSpec,
    Directive,
    IncompleteAmount,
    InterpolationError,
    LedgerError,
    Open,
    Options,
    Position,
    Posting,
    RawDirective,
    RawPosting,
    RawTransaction,
    ReductionError,
    Transaction,
    position_to_string,
)


class _Refer(NamedTuple):
    posting_index: int
    units_currency: str | type[MISSING] | None
    cost_currency: str | type[MISSING] | None
    price_currency: str | type[MISSING] | None


class _MissingType(enum.Enum):
    UNITS = 1
    COST_PER = 2
    COST_TOTAL = 3
    PRICE = 4


def _get_bucket_currency(refer: _Refer) -> str | None:
    if isinstance(refer.cost_currency, str):
        return refer.cost_currency
    if isinstance(refer.price_currency, str):
        return refer.price_currency
    if (
        refer.cost_currency is None
        and refer.price_currency is None
        and isinstance(refer.units_currency, str)
    ):
        return refer.units_currency
    return None


def _refer_index(refer: _Refer) -> int:
    return refer[0]


def _categorize_by_currency(
    entry: Transaction | RawTransaction,
    balances: dict[str, Inventory],
) -> tuple[list[tuple[str, list[_Refer]]], list[LedgerError]]:
    errors: list[LedgerError] = []
    groups: dict[str, list[_Refer]] = {}
    sortdict: dict[str, int] = {}
    auto_postings: list[_Refer] = []
    unknown: list[_Refer] = []
    has_missing = False
    missing_sentinel = MISSING
    tuple_new: Any = tuple.__new__
    refer_type = _Refer

    for index, posting in enumerate(entry[7]):
        units = posting[1]
        cost = posting[2]
        price = posting[3]

        units_currency: str | type[MISSING] | None = (
            units[1] if units is not None else None
        )
        cost_any: Any = cost
        cost_currency: str | type[MISSING] | None = (
            cost_any[2]
            if type(cost) is CostSpec
            else (cost_any[1] if cost is not None else None)
        )
        price_currency: str | type[MISSING] | None = (
            price[1] if price is not None else None
        )

        if cost_currency is missing_sentinel and type(price_currency) is str:
            cost_currency = price_currency
        if price_currency is missing_sentinel and type(cost_currency) is str:
            price_currency = cost_currency

        if (
            units_currency is missing_sentinel
            or cost_currency is missing_sentinel
            or price_currency is missing_sentinel
        ):
            has_missing = True

        refer = tuple_new(
            refer_type, (index, units_currency, cost_currency, price_currency),
        )

        if units is None and cost_currency is None and price_currency is None:
            auto_postings.append(refer)
        else:
            if type(cost_currency) is str:
                currency: str | None = cost_currency
            elif type(price_currency) is str:
                currency = price_currency
            elif (
                cost_currency is None
                and price_currency is None
                and type(units_currency) is str
            ):
                currency = units_currency
            else:
                currency = None
            if currency is not None:
                glist = groups.get(currency)
                if glist is None:
                    groups[currency] = [refer]
                    sortdict[currency] = index
                else:
                    glist.append(refer)
            else:
                unknown.append(refer)

    if len(unknown) == 1 and len(groups) == 1:
        index, units_currency, cost_currency, price_currency = unknown.pop()
        other_currency = next(iter(groups))
        if price_currency is None and cost_currency is None:
            units_currency = other_currency
        else:
            if price_currency is missing_sentinel:
                price_currency = other_currency
            if cost_currency is missing_sentinel:
                cost_currency = other_currency
        refer = tuple_new(
            refer_type, (index, units_currency, cost_currency, price_currency),
        )
        currency = _get_bucket_currency(refer)
        if currency is None:
            raise ValueError('Expected non-null bucket currency')
        glist = groups.get(currency)
        if glist is None:
            groups[currency] = [refer]
            sortdict[currency] = index
        else:
            glist.append(refer)

    for refer in unknown:
        index, units_currency, cost_currency, price_currency = refer
        posting = entry[7][index]
        balance = balances.get(posting.account)
        if balance is None:
            balance = Inventory()

        if units_currency is missing_sentinel:
            balance_currencies = balance.currencies()
            if len(balance_currencies) == 1:
                units_currency = balance_currencies.pop()

        if cost_currency is missing_sentinel or price_currency is missing_sentinel:
            balance_cost_currencies = balance.cost_currencies()
            if len(balance_cost_currencies) == 1:
                bal_cost_cur = balance_cost_currencies.pop()
                if price_currency is missing_sentinel:
                    price_currency = bal_cost_cur
                if cost_currency is missing_sentinel:
                    cost_currency = bal_cost_cur

        resolved = tuple_new(
            refer_type, (index, units_currency, cost_currency, price_currency),
        )
        currency = _get_bucket_currency(resolved)
        if currency is not None:
            glist = groups.get(currency)
            if glist is None:
                groups[currency] = [resolved]
                sortdict[currency] = index
            else:
                glist.append(resolved)
        else:
            errors.append(
                CategorizationError(
                    posting.meta or entry.meta,
                    f'Failed to categorize posting {index + 1}',
                    entry,
                ),
            )

    if has_missing:
        for refers in groups.values():
            for rindex, refer in enumerate(refers):
                if refer[1] is missing_sentinel:
                    posting = entry[7][refer[0]]
                    balance = balances.get(posting.account)
                    if balance is None:
                        continue
                    balance_currencies = balance.currencies()
                    if len(balance_currencies) == 1:
                        refers[rindex] = tuple_new(
                            refer_type,
                            (refer[0], balance_currencies.pop(), refer[2], refer[3]),
                        )

    if len(auto_postings) > 1:
        refer = auto_postings[-1]
        posting = entry[7][refer[0]]
        errors.append(
            CategorizationError(
                posting.meta or entry.meta,
                'You may not have more than one auto-posting per currency',
                entry,
            ),
        )
        auto_postings = auto_postings[:1]

    for refer in auto_postings:
        r_idx = refer[0]
        for currency, glist in groups.items():
            glist.append(tuple_new(refer_type, (r_idx, currency, None, None)))

    if has_missing:
        for refers in groups.values():
            for refer in refers:
                posting = entry[7][refer[0]]
                for cur_val, name in (
                    (refer[1], 'units'),
                    (refer[2], 'cost'),
                    (refer[3], 'price'),
                ):
                    if cur_val is missing_sentinel:
                        errors.append(
                            CategorizationError(
                                posting.meta or entry.meta,
                                f'Could not resolve {name} currency',
                                entry,
                            ),
                        )

    if len(groups) <= 1:
        return list(groups.items()), errors
    sorted_groups = sorted(groups.items(), key=lambda item: sortdict[item[0]])
    return sorted_groups, errors


def _replace_currencies(
    postings: Sequence[AnyPosting],
    refer_groups: list[tuple[str, list[_Refer]]],
) -> list[tuple[str, list[RawPosting]]]:
    new_groups: list[tuple[str, list[RawPosting]]] = []
    tuple_new: Any = tuple.__new__
    raw_posting_type = RawPosting
    amt_type = Amount
    inc_type = IncompleteAmount
    costspec_type = CostSpec
    missing_sentinel = MISSING
    dec_type = Decimal

    for currency, refers in refer_groups:
        ordered_refers = refers
        n_refers = len(refers)
        if n_refers > 1:
            for i in range(1, n_refers):
                if refers[i][0] < refers[i - 1][0]:
                    ordered_refers = sorted(refers, key=_refer_index)
                    break
        new_postings: list[RawPosting] = []
        for refer in ordered_refers:
            posting = postings[refer[0]]
            units = posting[1]
            cost = posting[2]
            price = posting[3]
            orig_cost = cost
            orig_price = price

            if units is None:
                new_units: Amount | IncompleteAmount | None = tuple_new(
                    inc_type, (missing_sentinel, refer[1]),
                )
            elif type(units) is inc_type:
                ucur = refer[1] if units[1] is missing_sentinel else units[1]
                if type(units[0]) is dec_type and type(ucur) is str:
                    new_units = tuple_new(amt_type, (units[0], ucur))
                else:
                    new_units = tuple_new(inc_type, (units[0], ucur))
            else:
                new_units = units

            if type(cost) is costspec_type and cost[2] is missing_sentinel:
                cost = tuple_new(costspec_type, (cost[0], cost[1], refer[2], *cost[3:]))

            if type(price) is inc_type:
                pcur = refer[3] if price[1] is missing_sentinel else price[1]
                if type(price[0]) is dec_type and type(pcur) is str:
                    price = tuple_new(amt_type, (price[0], pcur))
                else:
                    price = tuple_new(inc_type, (price[0], pcur))

            if (
                type(posting) is raw_posting_type
                and new_units is units
                and cost is orig_cost
                and price is orig_price
            ):
                new_postings.append(posting)
            else:
                new_postings.append(
                    tuple_new(
                        raw_posting_type,
                        (posting[0], new_units, cost, price, posting[4], posting[5]),
                    ),
                )
        new_groups.append((currency, new_postings))
    return new_groups


def _compute_cost_number(costspec: CostSpec, units: Amount) -> Decimal | None:
    number_per = costspec.number_per
    number_total = costspec.number_total
    if number_per is MISSING or number_total is MISSING:
        return None
    if isinstance(number_total, Decimal):
        cost_total = number_total
        units_number = abs(units.number)
        if units_number == ZERO:
            return None
        if isinstance(number_per, Decimal):
            cost_total += number_per * units_number
        return cost_total / units_number
    if isinstance(number_per, Decimal):
        return number_per
    return None


def _booking_method_strict(
    entry: Transaction | RawTransaction,
    posting: RawPosting,
    matches: list[Position],
) -> tuple[list[RawPosting], list[Position], list[LedgerError], bool]:
    booked_reductions: list[RawPosting] = []
    booked_matches: list[Position] = []
    errors: list[LedgerError] = []
    insufficient = False
    if not isinstance(posting.units, Amount):
        raise TypeError(f'Expected Amount units, got {posting.units!r}')

    if len(matches) > 1:
        sum_matches = sum((p.units.number for p in matches), ZERO)
        if sum_matches == -posting.units.number:
            booked_reductions.extend(
                posting._replace(units=-match.units, cost=match.cost)
                for match in matches
            )
        else:
            matches_str = ', '.join(position_to_string(m) for m in matches)
            errors.append(
                AmbiguousMatchError(
                    entry.meta,
                    f'Ambiguous matches for "{position_to_string(posting)}": '
                    f'{matches_str}',
                    entry,
                ),
            )
    else:
        match = matches[0]
        sign = -1 if posting.units.number < ZERO else 1
        number = min(abs(match.units.number), abs(posting.units.number))
        match_units = Amount(number * sign, match.units.currency)
        booked_reductions.append(posting._replace(units=match_units, cost=match.cost))
        booked_matches.append(match)
        insufficient = match_units.number != posting.units.number

    return booked_reductions, booked_matches, errors, insufficient


def _booking_method_strict_with_size(
    entry: Transaction | RawTransaction,
    posting: RawPosting,
    matches: list[Position],
) -> tuple[list[RawPosting], list[Position], list[LedgerError], bool]:
    booked_reductions, booked_matches, errors, insufficient = _booking_method_strict(
        entry, posting, matches,
    )
    if not isinstance(posting.units, Amount):
        raise TypeError(f'Expected Amount units, got {posting.units!r}')
    if errors and len(matches) > 1:
        number = -posting.units.number
        matching_units = [m for m in matches if number == m.units.number]
        if matching_units:
            matching_units.sort(
                key=lambda m: (
                    m.cost.date
                    if m.cost is not None and m.cost.date is not None
                    else datetime.date.min
                ),
            )
            match = matching_units[0]
            booked_reductions.append(
                posting._replace(units=-match.units, cost=match.cost),
            )
            booked_matches.append(match)
            insufficient = False
            errors = []
    return booked_reductions, booked_matches, errors, insufficient


def _booking_method_xifo[T: (datetime.date, Decimal)](
    _entry: Transaction | RawTransaction,
    posting: RawPosting,
    matches: list[Position],
    key_fn: Callable[[Position], T],
    reverse_order: bool,
) -> tuple[list[RawPosting], list[Position], list[LedgerError], bool]:
    booked_reductions: list[RawPosting] = []
    booked_matches: list[Position] = []
    if not isinstance(posting.units, Amount):
        raise TypeError(f'Expected Amount units, got {posting.units!r}')

    sign = -1 if posting.units.number < ZERO else 1
    remaining = abs(posting.units.number)

    for match in sorted(matches, key=key_fn, reverse=reverse_order):
        if remaining <= ZERO:
            break
        if match.units.number * sign > ZERO:
            continue
        size = min(abs(match.units.number), remaining)
        booked_reductions.append(
            posting._replace(
                units=Amount(size * sign, match.units.currency),
                cost=match.cost,
            ),
        )
        booked_matches.append(match)
        remaining -= size

    return booked_reductions, booked_matches, [], remaining > ZERO


def _cost_date_key(pos: Position) -> datetime.date:
    if pos.cost is None:
        raise ValueError('Expected position with cost')
    return pos.cost.date if pos.cost.date is not None else datetime.date.min


def _cost_number_key(pos: Position) -> Decimal:
    if pos.cost is None:
        raise ValueError('Expected position with cost')
    return pos.cost.number


def _booking_method_fifo(
    entry: Transaction | RawTransaction,
    posting: RawPosting,
    matches: list[Position],
) -> tuple[list[RawPosting], list[Position], list[LedgerError], bool]:
    return _booking_method_xifo(entry, posting, matches, _cost_date_key, False)


def _booking_method_lifo(
    entry: Transaction | RawTransaction,
    posting: RawPosting,
    matches: list[Position],
) -> tuple[list[RawPosting], list[Position], list[LedgerError], bool]:
    return _booking_method_xifo(entry, posting, matches, _cost_date_key, True)


def _booking_method_hifo(
    entry: Transaction | RawTransaction,
    posting: RawPosting,
    matches: list[Position],
) -> tuple[list[RawPosting], list[Position], list[LedgerError], bool]:
    return _booking_method_xifo(entry, posting, matches, _cost_number_key, True)


def _booking_method_none(
    _entry: Transaction | RawTransaction,
    posting: RawPosting,
    _matches: list[Position],
) -> tuple[list[RawPosting], list[Position], list[LedgerError], bool]:
    return [posting], [], [], False


def _booking_method_average(
    entry: Transaction | RawTransaction,
    _posting: RawPosting,
    _matches: list[Position],
) -> tuple[list[RawPosting], list[Position], list[LedgerError], bool]:
    return (
        [],
        [],
        [AmbiguousMatchError(entry.meta, 'AVERAGE method is not supported', entry)],
        False,
    )


_BookingFn = Callable[
    [Transaction | RawTransaction, RawPosting, list[Position]],
    tuple[list[RawPosting], list[Position], list[LedgerError], bool],
]

_BOOKING_METHODS: dict[Booking, _BookingFn] = {
    Booking.STRICT: _booking_method_strict,
    Booking.STRICT_WITH_SIZE: _booking_method_strict_with_size,
    Booking.FIFO: _booking_method_fifo,
    Booking.LIFO: _booking_method_lifo,
    Booking.HIFO: _booking_method_hifo,
    Booking.NONE: _booking_method_none,
    Booking.AVERAGE: _booking_method_average,
}


def _handle_ambiguous_matches(
    entry: Transaction | RawTransaction,
    posting: RawPosting,
    matches: list[Position],
    method: Booking,
) -> tuple[list[RawPosting], list[Position], list[LedgerError]]:
    fn = _BOOKING_METHODS[method]
    booked_reductions, booked_matches, errors, insufficient = fn(
        entry, posting, matches,
    )
    if insufficient:
        matches_str = ', '.join(position_to_string(m) for m in matches)
        errors.append(
            AmbiguousMatchError(
                entry.meta,
                f'Not enough lots to reduce "{position_to_string(posting)}": '
                f'{matches_str}',
                entry,
            ),
        )
    return booked_reductions, booked_matches, errors


def _book_reductions(
    entry: Transaction | RawTransaction,
    group_postings: list[RawPosting],
    balances: dict[str, Inventory],
    methods: dict[str, Booking],
) -> tuple[list[RawPosting], list[LedgerError]]:
    errors: list[LedgerError] = []
    local_balances: dict[str, Inventory] | None = None
    booked_postings: list[RawPosting] = []
    tuple_new: Any = tuple.__new__
    booking_none = Booking.NONE
    booking_fifo = Booking.FIFO
    amt_type = Amount
    costspec_type = CostSpec
    n_postings = len(group_postings)

    for p_idx, posting in enumerate(group_postings):
        units = posting[1]
        costspec = posting[2]

        if costspec is None or type(units) is not amt_type:
            booked_postings.append(posting)
            continue

        if type(costspec) is not costspec_type:
            booked_postings.append(posting)
            continue

        acct = posting[0]
        method = methods[acct]
        balance = local_balances.get(acct) if local_balances is not None else None
        owned = balance is not None
        if not owned:
            balance = balances.get(acct)

        if (
            method is not booking_none
            and balance is not None
            and balance.is_reduced_by(units)
        ):
            cost_number = _compute_cost_number(costspec, units)
            units_currency = units[1]
            spec_currency = costspec[2]
            spec_cur_str = spec_currency if type(spec_currency) is str else None
            spec_date = costspec[3]
            spec_label = costspec[4]
            fifo_res = (
                balance.reduce_fifo(
                    units[0],
                    units_currency,
                    cost_number,
                    spec_cur_str,
                    spec_date,
                    spec_label,
                )
                if method is booking_fifo
                else None
            )
            if fifo_res is not None:
                p_type = type(posting)
                p_tail = posting[3:]
                reduction_postings = [
                    tuple_new(p_type, (acct, r_units, r_cost, *p_tail))
                    for r_units, r_cost in fifo_res
                ]
            else:
                matches: list[Position] = []
                for pos in balance:
                    if units_currency and pos[0][1] != units_currency:
                        continue
                    pos_cost = pos[1]
                    if pos_cost is None:
                        continue
                    if cost_number is not None and pos_cost[0] != cost_number:
                        continue
                    if spec_cur_str is not None and pos_cost[1] != spec_cur_str:
                        continue
                    if spec_date and pos_cost[2] != spec_date:
                        continue
                    if spec_label and pos_cost[3] != spec_label:
                        continue
                    matches.append(pos)

                if not matches:
                    posting_repr = (
                        f'Posting(account={posting.account!r}, '
                        f'units={posting.units!r}, '
                        f'cost={posting.cost!r}, '
                        f'price={posting.price!r}, '
                        f'flag={posting.flag!r}, '
                        f'meta={posting.meta!r})'
                    )
                    errors.append(
                        ReductionError(
                            entry.meta,
                            f'No position matches "{posting_repr}" '
                            f'against balance {balance}',
                            entry,
                        ),
                    )
                    return [], errors

                reduction_postings, _, ambi_errors = _handle_ambiguous_matches(
                    entry, posting, matches, method,
                )
                if ambi_errors:
                    errors.extend(ambi_errors)
                    return [], errors

            booked_postings.extend(reduction_postings)
            if p_idx + 1 < n_postings:
                need_local = False
                for j in range(p_idx + 1, n_postings):
                    later = group_postings[j]
                    if later[0] == acct and later[2] is not None:
                        need_local = True
                        break
                if need_local:
                    if not owned:
                        balance = Inventory(balance)
                        if local_balances is None:
                            local_balances = {acct: balance}
                        else:
                            local_balances[acct] = balance
                    for red in reduction_postings:
                        balance.add_position(red)
        elif costspec[3] is None:
            booked_postings.append(
                tuple_new(
                    type(posting),
                    (
                        acct,
                        units,
                        tuple_new(
                            costspec_type,
                            (*costspec[:3], entry[1], *costspec[4:]),
                        ),
                        *posting[3:],
                    ),
                ),
            )
        else:
            booked_postings.append(posting)

    return booked_postings, errors


def _convert_costspec_to_cost(
    posting: RawPosting,
    entry: Transaction | RawTransaction,
    errors: list[LedgerError],
) -> Posting | None:
    units = posting[1]
    if type(units) is not Amount:
        errors.append(
            BookingError(entry[0], 'Transaction has incomplete elements', entry),
        )
        return None
    price = posting[3]
    if price is not None and type(price) is not Amount:
        errors.append(
            BookingError(entry[0], 'Transaction has incomplete elements', entry),
        )
        return None
    cost = posting[2]
    final_cost: Cost | None
    tuple_new: Any = tuple.__new__
    if isinstance(cost, CostSpec):
        cost_cur = cost[2]
        if type(cost_cur) is not str:
            errors.append(
                BookingError(entry[0], 'Transaction has incomplete elements', entry),
            )
            return None
        number_per = cost[0]
        number_total = cost[1]
        if type(number_total) is Decimal:
            units_number = abs(units[0])
            if units_number == ZERO:
                errors.append(
                    InterpolationError(
                        posting[5] or entry[0],
                        f'Amount is zero: "{units}"',
                        None,
                    ),
                )
                return None
            cost_total = number_total
            if type(number_per) is Decimal:
                cost_total += number_per * units_number
            unit_cost = cost_total / units_number
        elif type(number_per) is Decimal:
            unit_cost = number_per
        else:
            errors.append(
                BookingError(entry[0], 'Transaction has incomplete elements', entry),
            )
            return None
        final_cost = tuple_new(Cost, (unit_cost, cost_cur, cost[3], cost[4]))
    else:
        final_cost = cost
    return tuple_new(
        Posting,
        (posting[0], units, final_cost, price, posting[4], posting[5]),
    )


def _interpolate_group(
    entry: Transaction | RawTransaction,
    postings: list[RawPosting],
    currency: str,
    tolerances: Mapping[str, Decimal],
) -> tuple[list[Posting], list[LedgerError]]:
    errors: list[LedgerError] = []
    incomplete: list[tuple[_MissingType, int]] = []
    dec_type = Decimal
    costspec_type = CostSpec
    missing_sentinel = MISSING
    tuple_new: Any = tuple.__new__

    for index, posting in enumerate(postings):
        units = posting[1]
        cost = posting[2]
        price = posting[3]

        if units is None or type(units[0]) is not dec_type:
            incomplete.append((_MissingType.UNITS, index))

        if type(cost) is costspec_type:
            if cost[0] is missing_sentinel:
                incomplete.append((_MissingType.COST_PER, index))
            if cost[1] is missing_sentinel:
                incomplete.append((_MissingType.COST_TOTAL, index))

        if price is not None and type(price[0]) is not dec_type:
            incomplete.append((_MissingType.PRICE, index))

    out_postings: list[Posting] = []
    if not incomplete:
        for p in postings:
            converted = _convert_costspec_to_cost(p, entry, errors)
            if converted is not None:
                out_postings.append(converted)
    elif len(incomplete) > 1:
        _, posting_index = incomplete[0]
        meta = postings[posting_index][5] or entry[0]
        errors.append(
            InterpolationError(
                meta,
                f"Too many missing numbers for currency group '{currency}'",
                None,
            ),
        )
        return [], errors
    else:
        missing, index = incomplete[0]
        incomplete_posting = postings[index]

        other_converted: list[Posting] = []
        converted_slots: list[Posting | None] = []
        automatic_residual = interpolate.AUTOMATIC_RESIDUAL
        zero = ZERO
        weight_sum = zero
        first_wcur: str | None = None
        single_cur = True
        for i, p in enumerate(postings):
            if i == index:
                converted_slots.append(None)
            else:
                conv = _convert_costspec_to_cost(p, entry, errors)
                if conv is not None:
                    other_converted.append(conv)
                    if single_cur:
                        pmeta = conv[5]
                        if pmeta is None or not pmeta.get(automatic_residual):
                            c_units = conv[1]
                            c_cost = conv[2]
                            if c_cost is not None:
                                w_cur = c_cost[1]
                                w_num = c_cost[0] * c_units[0]
                            else:
                                c_price = conv[3]
                                if c_price is not None:
                                    w_cur = c_price[1]
                                    w_num = c_price[0] * c_units[0]
                                else:
                                    w_cur = c_units[1]
                                    w_num = c_units[0]
                            if first_wcur is None:
                                first_wcur = w_cur
                                weight_sum = w_num
                            elif w_cur == first_wcur:
                                weight_sum += w_num
                            else:
                                single_cur = False
                converted_slots.append(conv)

        if single_cur:
            weight = -weight_sum if weight_sum != zero else zero
        else:
            residual = interpolate.compute_residual(other_converted)
            if not residual.is_empty():
                respos = next(iter(residual))
                weight = -respos.units.number
            else:
                weight = zero

        new_raw: RawPosting | None = None
        fast_posting: Posting | None = None
        if missing == _MissingType.UNITS:
            units = incomplete_posting[1]
            if units is None or type(units[1]) is not str:
                raise TypeError('Expected units with string currency')
            u_cur = units[1]
            cost = incomplete_posting[2]
            if cost is None and incomplete_posting[3] is None:
                units_number = interpolate.quantize_with_tolerance(
                    tolerances, u_cur, weight,
                )
                if weight != zero:
                    p_meta = incomplete_posting[5]
                    new_meta = p_meta.copy() if p_meta is not None else {}
                    new_meta[interpolate.AUTOMATIC_META] = True
                    fast_posting = tuple_new(
                        Posting,
                        (
                            incomplete_posting[0],
                            tuple_new(Amount, (units_number, u_cur)),
                            None,
                            None,
                            incomplete_posting[4],
                            new_meta,
                        ),
                    )
            else:
                if type(cost) is costspec_type:
                    if cost[0] == zero:
                        errors.append(
                            InterpolationError(
                                incomplete_posting[5] or entry[0],
                                'Cannot infer per-unit cost only from total',
                                None,
                            ),
                        )
                        return [], errors
                    if type(cost[0]) is not dec_type:
                        raise TypeError('Expected Decimal cost.number_per')
                    cost_total = (
                        cost[1] if type(cost[1]) is dec_type else zero
                    )
                    units_number = (weight - cost_total) / cost[0]
                elif type(cost) is Cost:
                    units_number = weight / cost[0]
                elif type(incomplete_posting[3]) is Amount:
                    units_number = weight / incomplete_posting[3][0]
                else:
                    units_number = weight

                units_number = interpolate.quantize_with_tolerance(
                    tolerances, u_cur, units_number,
                )
                if weight != zero:
                    new_raw = tuple_new(
                        type(incomplete_posting),
                        (
                            incomplete_posting[0],
                            tuple_new(Amount, (units_number, u_cur)),
                            *incomplete_posting[2:],
                        ),
                    )
        elif missing == _MissingType.COST_PER:
            units = incomplete_posting[1]
            cost = incomplete_posting[2]
            if type(units) is not Amount or type(cost) is not costspec_type:
                raise TypeError('Expected Amount units and CostSpec cost')
            if units[0] != zero:
                cost_total = cost[1] if type(cost[1]) is dec_type else zero
                number_per = (weight - cost_total) / units[0]
                new_raw = tuple_new(
                    type(incomplete_posting),
                    (
                        incomplete_posting[0],
                        units,
                        tuple_new(costspec_type, (number_per, *cost[1:])),
                        *incomplete_posting[3:],
                    ),
                )
        elif missing == _MissingType.COST_TOTAL:
            units = incomplete_posting[1]
            cost = incomplete_posting[2]
            if type(units) is not Amount or type(cost) is not costspec_type:
                raise TypeError('Expected Amount units and CostSpec cost')
            if type(cost[0]) is not dec_type:
                raise TypeError('Expected Decimal cost.number_per')
            number_total = weight - cost[0] * units[0]
            new_raw = tuple_new(
                type(incomplete_posting),
                (
                    incomplete_posting[0],
                    units,
                    tuple_new(
                        costspec_type, (cost[0], number_total, *cost[2:]),
                    ),
                    *incomplete_posting[3:],
                ),
            )
        elif missing == _MissingType.PRICE:
            units = incomplete_posting[1]
            if incomplete_posting[2] is not None:
                errors.append(
                    InterpolationError(
                        incomplete_posting[5] or entry[0],
                        'Cannot infer price for postings with units held at cost',
                        None,
                    ),
                )
                return [], errors
            if type(units) is not Amount:
                raise TypeError(f'Expected Amount units, got {units!r}')
            inc_price = incomplete_posting[3]
            if inc_price is None or type(inc_price[1]) is not str:
                raise TypeError('Expected price with string currency')
            if units[0] == zero:
                errors.append(
                    InterpolationError(
                        incomplete_posting[5] or entry[0],
                        f'Amount is zero: "{units}"',
                        None,
                    ),
                )
                return [], errors
            new_price_number = abs(weight / units[0])
            new_raw = tuple_new(
                type(incomplete_posting),
                (
                    incomplete_posting[0],
                    units,
                    incomplete_posting[2],
                    tuple_new(Amount, (new_price_number, inc_price[1])),
                    incomplete_posting[4],
                    incomplete_posting[5],
                ),
            )
        else:
            raise AssertionError(f'Invalid missing type: {missing}')

        if fast_posting is not None:
            converted_slots[index] = fast_posting
        elif new_raw is not None:
            new_meta = dict(new_raw[5]) if new_raw[5] is not None else {}
            new_meta[interpolate.AUTOMATIC_META] = True
            new_raw = tuple_new(type(new_raw), (*new_raw[:5], new_meta))
            conv_new = _convert_costspec_to_cost(new_raw, entry, errors)
            converted_slots[index] = conv_new
        else:
            converted_slots.pop(index)

        out_postings = [slot for slot in converted_slots if slot is not None]

    for posting in out_postings:
        p_cost = posting[2]
        if p_cost is None:
            continue
        if posting[1][0] == ZERO:
            errors.append(
                InterpolationError(
                    posting.meta or entry.meta,
                    f'Amount is zero: "{posting.units}"',
                    None,
                ),
            )
        if p_cost[0] < ZERO:
            errors.append(
                InterpolationError(
                    posting.meta or entry.meta,
                    f'Cost is negative: "{p_cost}"',
                    None,
                ),
            )

    return out_postings, errors


def _posting_needs_balance_tracking(p: AnyPosting) -> bool:
    if p.cost is not None:
        return True
    if p.units is None and p.price is not None:
        return True
    if isinstance(p.units, IncompleteAmount) and p.units.currency is MISSING:
        return True
    return isinstance(p.price, IncompleteAmount) and p.price.currency is MISSING


def book(
    incomplete_entries: Sequence[RawDirective],
    options_map: Options,
    initial_balances: dict[str, Inventory] | None = None,
) -> tuple[list[Directive], list[LedgerError]]:
    default_method: Booking = options_map['booking_method']
    booking_methods: dict[str, Booking] = collections.defaultdict(
        lambda: default_method,
    )
    tracked_accounts: set[str] | None = None
    amount_type = Amount
    if initial_balances is None:
        tracked: set[str] = set()
        needs_tracking = _posting_needs_balance_tracking
        for entry in incomplete_entries:
            if isinstance(entry, (RawTransaction, Transaction)):
                for p in entry.postings:
                    if (
                        p[2] is None
                        and p[3] is None
                        and type(p[1]) is amount_type
                    ):
                        continue
                    if needs_tracking(p):
                        tracked.add(p.account)
            elif isinstance(entry, Open) and entry.booking is not None:
                booking_methods[entry.account] = entry.booking
        tracked_accounts = tracked
    else:
        for entry in incomplete_entries:
            if isinstance(entry, Open) and entry.booking is not None:
                booking_methods[entry.account] = entry.booking

    balances: dict[str, Inventory] = (
        collections.defaultdict(Inventory)
        if initial_balances is None
        else initial_balances
    )
    new_entries: list[Directive] = []
    errors: list[LedgerError] = []
    use_precise = bool(options_map['use_precise_interpolation'])
    use_fast_tol = (
        not options_map['inferred_tolerance_default']
        and not options_map['infer_tolerance_from_cost']
    )
    tol_mult: Decimal = options_map['tolerance_multiplier']
    single_tol_cache: dict[tuple[str, int], interpolate.ImmutableDictWithDefault] = {}
    empty_tol = interpolate.ImmutableDictWithDefault({}, default=ZERO)
    expo_cache: dict[int, int] = {}
    expo_get = expo_cache.get
    automatic_meta = interpolate.AUTOMATIC_META
    automatic_tolerances = interpolate.AUTOMATIC_TOLERANCES
    new_append = new_entries.append
    tuple_new: Any = tuple.__new__

    for entry in incomplete_entries:
        if isinstance(entry, Transaction):
            postings = entry[7]
            all_plain = True
            fast_tol = use_fast_tol
            max_expo = 0
            if postings:
                first_cur: str | None = postings[0][1][1]
                for p in postings:
                    units = p[1]
                    if (
                        p[2] is not None
                        or p[3] is not None
                        or units[1] != first_cur
                    ):
                        all_plain = False
                        break
                    if fast_tol:
                        pmeta = p[5]
                        if pmeta is not None and automatic_meta in pmeta:
                            fast_tol = False
                            continue
                        num = units[0]
                        num_id = id(num)
                        expo = expo_get(num_id)
                        if expo is None:
                            raw_expo = num.as_tuple().exponent
                            expo = raw_expo if isinstance(raw_expo, int) else 0
                            expo_cache[num_id] = expo
                        if expo < 0 and (max_expo == 0 or expo > max_expo):
                            max_expo = expo
            else:
                first_cur = None
            if all_plain:
                if not fast_tol:
                    tolerances_max = interpolate.infer_tolerances(
                        postings, options_map, mode='max',
                    )
                elif max_expo == 0 or first_cur is None:
                    tolerances_max = empty_tol
                else:
                    key = (first_cur, max_expo)
                    tolerances_max = single_tol_cache.get(key)
                    if tolerances_max is None:
                        tolerances_max = interpolate.ImmutableDictWithDefault(
                            {first_cur: ONE.scaleb(max_expo) * tol_mult},
                            default=ZERO,
                        )
                        single_tol_cache[key] = tolerances_max
                meta = entry[0].copy()
                meta[automatic_tolerances] = tolerances_max
                booked_txn = tuple_new(type(entry), (meta, *entry[1:]))
                if tracked_accounts is None:
                    for p in postings:
                        balances[p.account].add_position(p)
                elif tracked_accounts:
                    for p in postings:
                        if p.account in tracked_accounts:
                            balances[p.account].add_position(p)
                new_append(booked_txn)
                continue

        if isinstance(entry, (Transaction, RawTransaction)):
            refer_groups, cat_errors = _categorize_by_currency(entry, balances)
            if cat_errors:
                errors.extend(cat_errors)
                continue
            posting_groups = _replace_currencies(entry.postings, refer_groups)

            tolerances_max = interpolate.infer_tolerances(
                entry.postings, options_map, mode='max',
            )
            if use_precise:
                tolerances_interp = interpolate.infer_tolerances(
                    entry.postings, options_map, mode='min',
                )
            else:
                tolerances_interp = tolerances_max

            if len(posting_groups) == 1:
                currency, group_postings = posting_groups[0]
                booked_postings, booking_errors = _book_reductions(
                    entry, group_postings, balances, booking_methods,
                )
                if booking_errors:
                    errors.extend(booking_errors)
                    repl_postings: list[Posting] = []
                else:
                    repl_postings, interpolation_errors = _interpolate_group(
                        entry, booked_postings, currency, tolerances_interp,
                    )
                    if interpolation_errors:
                        errors.extend(interpolation_errors)
            else:
                repl_postings = []
                for currency, group_postings in posting_groups:
                    booked_postings, booking_errors = _book_reductions(
                        entry, group_postings, balances, booking_methods,
                    )
                    if booking_errors:
                        errors.extend(booking_errors)
                        continue

                    inter_postings, interpolation_errors = _interpolate_group(
                        entry, booked_postings, currency, tolerances_interp,
                    )
                    if interpolation_errors:
                        errors.extend(interpolation_errors)
                    repl_postings.extend(inter_postings)

            meta = entry[0].copy()
            meta[automatic_tolerances] = tolerances_max
            booked_txn = tuple_new(
                Transaction,
                (
                    meta,
                    entry[1],
                    entry[2],
                    entry[3],
                    entry[4],
                    entry[5],
                    entry[6],
                    repl_postings,
                ),
            )
            if tracked_accounts is None:
                for p in repl_postings:
                    balances[p[0]].add_position(p)
            elif tracked_accounts:
                for p in repl_postings:
                    acct = p[0]
                    if acct in tracked_accounts:
                        balances[acct].add_position(p)
            new_append(booked_txn)
        else:
            new_append(entry)

    return new_entries, errors
