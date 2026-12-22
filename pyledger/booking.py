import collections
import datetime
import enum
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from typing import NamedTuple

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


def _categorize_by_currency(
    entry: Transaction | RawTransaction,
    balances: dict[str, Inventory],
) -> tuple[list[tuple[str, list[_Refer]]], list[LedgerError]]:
    errors: list[LedgerError] = []
    groups: dict[str, list[_Refer]] = collections.defaultdict(list)
    sortdict: dict[str, int] = {}
    auto_postings: list[_Refer] = []
    unknown: list[_Refer] = []

    for index, posting in enumerate(entry.postings):
        units = posting.units
        cost = posting.cost
        price = posting.price

        units_currency: str | type[MISSING] | None = (
            units.currency if units is not None else None
        )
        cost_currency: str | type[MISSING] | None = (
            cost.currency if cost is not None else None
        )
        price_currency: str | type[MISSING] | None = (
            price.currency if price is not None else None
        )

        if cost_currency is MISSING and isinstance(price_currency, str):
            cost_currency = price_currency
        if price_currency is MISSING and isinstance(cost_currency, str):
            price_currency = cost_currency

        refer = _Refer(index, units_currency, cost_currency, price_currency)

        if units is None and cost_currency is None and price_currency is None:
            auto_postings.append(refer)
        else:
            currency = _get_bucket_currency(refer)
            if currency is not None:
                sortdict.setdefault(currency, index)
                groups[currency].append(refer)
            else:
                unknown.append(refer)

    if len(unknown) == 1 and len(groups) == 1:
        index, units_currency, cost_currency, price_currency = unknown.pop()
        other_currency = next(iter(groups.keys()))
        if price_currency is None and cost_currency is None:
            units_currency = other_currency
        else:
            if price_currency is MISSING:
                price_currency = other_currency
            if cost_currency is MISSING:
                cost_currency = other_currency
        refer = _Refer(index, units_currency, cost_currency, price_currency)
        currency = _get_bucket_currency(refer)
        if currency is None:
            raise ValueError('Expected non-null bucket currency')
        sortdict.setdefault(currency, index)
        groups[currency].append(refer)

    for refer in unknown:
        index, units_currency, cost_currency, price_currency = refer
        posting = entry.postings[index]
        balance = balances.get(posting.account)
        if balance is None:
            balance = Inventory()

        if units_currency is MISSING:
            balance_currencies = balance.currencies()
            if len(balance_currencies) == 1:
                units_currency = balance_currencies.pop()

        if cost_currency is MISSING or price_currency is MISSING:
            balance_cost_currencies = balance.cost_currencies()
            if len(balance_cost_currencies) == 1:
                bal_cost_cur = balance_cost_currencies.pop()
                if price_currency is MISSING:
                    price_currency = bal_cost_cur
                if cost_currency is MISSING:
                    cost_currency = bal_cost_cur

        resolved = _Refer(index, units_currency, cost_currency, price_currency)
        currency = _get_bucket_currency(resolved)
        if currency is not None:
            sortdict.setdefault(currency, index)
            groups[currency].append(resolved)
        else:
            errors.append(
                CategorizationError(
                    posting.meta or entry.meta,
                    f'Failed to categorize posting {index + 1}',
                    entry,
                ),
            )

    for refers in groups.values():
        for rindex, refer in enumerate(refers):
            if refer.units_currency is MISSING:
                posting = entry.postings[refer.posting_index]
                balance = balances.get(posting.account)
                if balance is None:
                    continue
                balance_currencies = balance.currencies()
                if len(balance_currencies) == 1:
                    refers[rindex] = refer._replace(
                        units_currency=balance_currencies.pop(),
                    )

    if len(auto_postings) > 1:
        refer = auto_postings[-1]
        posting = entry.postings[refer.posting_index]
        errors.append(
            CategorizationError(
                posting.meta or entry.meta,
                'You may not have more than one auto-posting per currency',
                entry,
            ),
        )
        auto_postings = auto_postings[:1]

    for refer in auto_postings:
        for currency, glist in groups.items():
            sortdict.setdefault(currency, refer.posting_index)
            glist.append(_Refer(refer.posting_index, currency, None, None))

    for refers in groups.values():
        for refer in refers:
            posting = entry.postings[refer.posting_index]
            for cur_val, name in (
                (refer.units_currency, 'units'),
                (refer.cost_currency, 'cost'),
                (refer.price_currency, 'price'),
            ):
                if cur_val is MISSING:
                    errors.append(
                        CategorizationError(
                            posting.meta or entry.meta,
                            f'Could not resolve {name} currency',
                            entry,
                        ),
                    )

    sorted_groups = sorted(groups.items(), key=lambda item: sortdict[item[0]])
    return sorted_groups, errors


def _replace_currencies(
    postings: Sequence[AnyPosting],
    refer_groups: list[tuple[str, list[_Refer]]],
) -> list[tuple[str, list[RawPosting]]]:
    new_groups: list[tuple[str, list[RawPosting]]] = []
    for currency, refers in refer_groups:
        new_postings: list[RawPosting] = []
        for refer in sorted(refers, key=lambda r: r.posting_index):
            posting = postings[refer.posting_index]
            units = posting.units
            cost = posting.cost
            price = posting.price

            if units is None:
                new_units: Amount | IncompleteAmount | None = IncompleteAmount(
                    MISSING, refer.units_currency,
                )
            elif isinstance(units, IncompleteAmount):
                ucur = (
                    refer.units_currency
                    if units.currency is MISSING
                    else units.currency
                )
                if isinstance(units.number, Decimal) and isinstance(ucur, str):
                    new_units = Amount(units.number, ucur)
                else:
                    new_units = IncompleteAmount(units.number, ucur)
            else:
                new_units = units

            if isinstance(cost, CostSpec) and cost.currency is MISSING:
                cost = cost._replace(currency=refer.cost_currency)

            if isinstance(price, IncompleteAmount):
                pcur = (
                    refer.price_currency
                    if price.currency is MISSING
                    else price.currency
                )
                if isinstance(price.number, Decimal) and isinstance(pcur, str):
                    price = Amount(price.number, pcur)
                else:
                    price = IncompleteAmount(price.number, pcur)

            new_postings.append(
                RawPosting(
                    posting.account,
                    new_units,
                    cost,
                    price,
                    posting.flag,
                    posting.meta,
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
    local_balances: dict[str, Inventory] = {}
    booked_postings: list[RawPosting] = []

    for posting in group_postings:
        units = posting.units
        costspec = posting.cost
        acct = posting.account

        if costspec is None or not isinstance(units, Amount):
            booked_postings.append(posting)
            continue

        if not isinstance(costspec, CostSpec):
            booked_postings.append(posting)
            continue

        method = methods[acct]
        if acct not in local_balances:
            previous_balance = balances.get(acct)
            local_balances[acct] = (
                Inventory(previous_balance)
                if previous_balance is not None
                else Inventory()
            )
        balance = local_balances[acct]

        if method is not Booking.NONE and balance.is_reduced_by(units):
            cost_number = _compute_cost_number(costspec, units)
            matches: list[Position] = []
            for pos in balance:
                if units.currency and pos.units.currency != units.currency:
                    continue
                if pos.cost is None:
                    continue
                if cost_number is not None and pos.cost.number != cost_number:
                    continue
                if (
                    isinstance(costspec.currency, str)
                    and pos.cost.currency != costspec.currency
                ):
                    continue
                if costspec.date and pos.cost.date != costspec.date:
                    continue
                if costspec.label and pos.cost.label != costspec.label:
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
            for red in reduction_postings:
                balance.add_position(red)
        else:
            aug_posting = (
                posting._replace(cost=costspec._replace(date=entry.date))
                if costspec.date is None
                else posting
            )
            booked_postings.append(aug_posting)

    return booked_postings, errors


def _convert_costspec_to_cost(
    posting: RawPosting,
    entry: Transaction | RawTransaction,
    errors: list[LedgerError],
) -> Posting | None:
    units = posting.units
    if not isinstance(units, Amount):
        errors.append(
            BookingError(entry.meta, 'Transaction has incomplete elements', entry),
        )
        return None
    price = posting.price
    if price is not None and not isinstance(price, Amount):
        errors.append(
            BookingError(entry.meta, 'Transaction has incomplete elements', entry),
        )
        return None
    cost = posting.cost
    final_cost: Cost | None
    if isinstance(cost, CostSpec):
        if not isinstance(cost.currency, str):
            errors.append(
                BookingError(entry.meta, 'Transaction has incomplete elements', entry),
            )
            return None
        number_per = cost.number_per
        number_total = cost.number_total
        if isinstance(number_total, Decimal):
            units_number = abs(units.number)
            if units_number == ZERO:
                errors.append(
                    InterpolationError(
                        posting.meta or entry.meta,
                        f'Amount is zero: "{units}"',
                        None,
                    ),
                )
                return None
            cost_total = number_total
            if isinstance(number_per, Decimal):
                cost_total += number_per * units_number
            unit_cost = cost_total / units_number
        elif isinstance(number_per, Decimal):
            unit_cost = number_per
        else:
            errors.append(
                BookingError(entry.meta, 'Transaction has incomplete elements', entry),
            )
            return None
        final_cost = Cost(unit_cost, cost.currency, cost.date, cost.label)
    else:
        final_cost = cost
    return Posting(
        posting.account,
        units,
        final_cost,
        price,
        posting.flag,
        posting.meta,
    )


def _interpolate_group(
    entry: Transaction | RawTransaction,
    postings: list[RawPosting],
    currency: str,
    tolerances: Mapping[str, Decimal],
) -> tuple[list[Posting], list[LedgerError]]:
    errors: list[LedgerError] = []
    incomplete: list[tuple[_MissingType, int]] = []

    for index, posting in enumerate(postings):
        units = posting.units
        cost = posting.cost
        price = posting.price

        if units is None or not isinstance(units.number, Decimal):
            incomplete.append((_MissingType.UNITS, index))

        if isinstance(cost, CostSpec):
            if cost.number_per is MISSING:
                incomplete.append((_MissingType.COST_PER, index))
            if cost.number_total is MISSING:
                incomplete.append((_MissingType.COST_TOTAL, index))

        if price is not None and not isinstance(price.number, Decimal):
            incomplete.append((_MissingType.PRICE, index))

    out_postings: list[Posting] = []
    if len(incomplete) == 0:
        for p in postings:
            converted = _convert_costspec_to_cost(p, entry, errors)
            if converted is not None:
                out_postings.append(converted)
    elif len(incomplete) > 1:
        _, posting_index = incomplete[0]
        meta = postings[posting_index].meta or entry.meta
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
        for i, p in enumerate(postings):
            if i == index:
                converted_slots.append(None)
            else:
                conv = _convert_costspec_to_cost(p, entry, errors)
                if conv is not None:
                    other_converted.append(conv)
                converted_slots.append(conv)

        residual = interpolate.compute_residual(other_converted)
        if not residual.is_empty():
            respos = next(iter(residual))
            weight = -respos.units.number
        else:
            weight = ZERO

        new_raw: RawPosting | None = None
        if missing == _MissingType.UNITS:
            units = incomplete_posting.units
            if units is None or not isinstance(units.currency, str):
                raise TypeError('Expected units with string currency')
            cost = incomplete_posting.cost
            if isinstance(cost, CostSpec):
                if cost.number_per == ZERO:
                    errors.append(
                        InterpolationError(
                            incomplete_posting.meta or entry.meta,
                            'Cannot infer per-unit cost only from total',
                            None,
                        ),
                    )
                    return [], errors
                if not isinstance(cost.number_per, Decimal):
                    raise TypeError('Expected Decimal cost.number_per')
                cost_total = (
                    cost.number_total
                    if isinstance(cost.number_total, Decimal)
                    else ZERO
                )
                units_number = (weight - cost_total) / cost.number_per
            elif isinstance(cost, Cost):
                units_number = weight / cost.number
            elif isinstance(incomplete_posting.price, Amount):
                units_number = weight / incomplete_posting.price.number
            else:
                units_number = weight

            units_number = interpolate.quantize_with_tolerance(
                tolerances, units.currency, units_number,
            )
            if weight != ZERO:
                new_raw = incomplete_posting._replace(
                    units=Amount(units_number, units.currency),
                )
        elif missing == _MissingType.COST_PER:
            units = incomplete_posting.units
            cost = incomplete_posting.cost
            if not isinstance(units, Amount) or not isinstance(cost, CostSpec):
                raise TypeError('Expected Amount units and CostSpec cost')
            if units.number != ZERO:
                cost_total = (
                    cost.number_total
                    if isinstance(cost.number_total, Decimal)
                    else ZERO
                )
                number_per = (weight - cost_total) / units.number
                new_raw = incomplete_posting._replace(
                    cost=cost._replace(number_per=number_per),
                )
        elif missing == _MissingType.COST_TOTAL:
            units = incomplete_posting.units
            cost = incomplete_posting.cost
            if not isinstance(units, Amount) or not isinstance(cost, CostSpec):
                raise TypeError('Expected Amount units and CostSpec cost')
            if not isinstance(cost.number_per, Decimal):
                raise TypeError('Expected Decimal cost.number_per')
            number_total = weight - cost.number_per * units.number
            new_raw = incomplete_posting._replace(
                cost=cost._replace(number_total=number_total),
            )
        elif missing == _MissingType.PRICE:
            units = incomplete_posting.units
            if incomplete_posting.cost is not None:
                errors.append(
                    InterpolationError(
                        incomplete_posting.meta or entry.meta,
                        'Cannot infer price for postings with units held at cost',
                        None,
                    ),
                )
                return [], errors
            if not isinstance(units, Amount):
                raise TypeError(f'Expected Amount units, got {units!r}')
            if incomplete_posting.price is None or not isinstance(
                incomplete_posting.price.currency, str,
            ):
                raise TypeError('Expected price with string currency')
            if units.number == ZERO:
                errors.append(
                    InterpolationError(
                        incomplete_posting.meta or entry.meta,
                        f'Amount is zero: "{units}"',
                        None,
                    ),
                )
                return [], errors
            new_price_number = abs(weight / units.number)
            new_raw = incomplete_posting._replace(
                price=Amount(new_price_number, incomplete_posting.price.currency),
            )
        else:
            raise AssertionError(f'Invalid missing type: {missing}')

        if new_raw is not None:
            new_meta = dict(new_raw.meta) if new_raw.meta is not None else {}
            new_meta[interpolate.AUTOMATIC_META] = True
            new_raw = new_raw._replace(meta=new_meta)
            conv_new = _convert_costspec_to_cost(new_raw, entry, errors)
            converted_slots[index] = conv_new
        else:
            converted_slots.pop(index)

        out_postings = [slot for slot in converted_slots if slot is not None]

    for posting in out_postings:
        if posting.cost is None:
            continue
        if posting.units.number == ZERO:
            errors.append(
                InterpolationError(
                    posting.meta or entry.meta,
                    f'Amount is zero: "{posting.units}"',
                    None,
                ),
            )
        if posting.cost.number < ZERO:
            errors.append(
                InterpolationError(
                    posting.meta or entry.meta,
                    f'Cost is negative: "{posting.cost}"',
                    None,
                ),
            )

    return out_postings, errors


def _fast_plain_tolerances(
    postings: list[Posting],
    tol_mult: Decimal,
    single_cache: dict[tuple[str, int], interpolate.ImmutableDictWithDefault],
    empty_tol: interpolate.ImmutableDictWithDefault,
) -> interpolate.ImmutableDictWithDefault | None:
    if not postings:
        return empty_tol
    first_cur = postings[0].units.currency
    max_expo = 0
    for p in postings:
        if p.price is not None or (
            p.meta is not None and interpolate.AUTOMATIC_META in p.meta
        ):
            return None
        if p.units.currency != first_cur:
            return None
        expo = p.units.number.as_tuple().exponent
        if isinstance(expo, int) and expo < 0 and (max_expo == 0 or expo > max_expo):
            max_expo = expo
    if max_expo == 0:
        return empty_tol
    key = (first_cur, max_expo)
    cached = single_cache.get(key)
    if cached is None:
        cached = interpolate.ImmutableDictWithDefault(
            {first_cur: ONE.scaleb(max_expo) * tol_mult},
            default=ZERO,
        )
        single_cache[key] = cached
    return cached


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
    if initial_balances is None:
        tracked: set[str] = set()
        for entry in incomplete_entries:
            if isinstance(entry, Open) and entry.booking is not None:
                booking_methods[entry.account] = entry.booking
            elif isinstance(entry, (RawTransaction, Transaction)):
                for p in entry.postings:
                    if _posting_needs_balance_tracking(p):
                        tracked.add(p.account)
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

    for entry in incomplete_entries:
        if isinstance(entry, Transaction):
            all_plain = True
            first_cur = entry.postings[0].units.currency if entry.postings else None
            for p in entry.postings:
                if (
                    p.cost is not None
                    or p.price is not None
                    or p.units.currency != first_cur
                ):
                    all_plain = False
                    break
            if all_plain:
                tolerances_max = (
                    _fast_plain_tolerances(
                        entry.postings, tol_mult, single_tol_cache, empty_tol,
                    )
                    if use_fast_tol
                    else None
                )
                if tolerances_max is None:
                    tolerances_max = interpolate.infer_tolerances(
                        entry.postings, options_map, mode='max',
                    )
                meta = entry.meta.copy()
                meta[interpolate.AUTOMATIC_TOLERANCES] = tolerances_max
                booked_txn = entry._replace(meta=meta)
                if tracked_accounts is None:
                    for p in booked_txn.postings:
                        balances[p.account].add_position(p)
                else:
                    for p in booked_txn.postings:
                        if p.account in tracked_accounts:
                            balances[p.account].add_position(p)
                new_entries.append(booked_txn)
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

            repl_postings: list[Posting] = []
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

            meta = entry.meta.copy()
            meta[interpolate.AUTOMATIC_TOLERANCES] = tolerances_max
            booked_txn = Transaction(
                meta,
                entry.date,
                entry.flag,
                entry.payee,
                entry.narration,
                entry.tags,
                entry.links,
                repl_postings,
            )
            if tracked_accounts is None:
                for p in repl_postings:
                    balances[p.account].add_position(p)
            else:
                for p in repl_postings:
                    if p.account in tracked_accounts:
                        balances[p.account].add_position(p)
            new_entries.append(booked_txn)
        else:
            new_entries.append(entry)

    return new_entries, errors
