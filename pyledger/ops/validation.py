from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

from .. import interpolate
from ..number import ZERO
from ..types import (
    Amount,
    Balance,
    Close,
    Commodity,
    Cost,
    Custom,
    Directive,
    Document,
    Event,
    LedgerError,
    Note,
    Open,
    Options,
    Pad,
    Price,
    Query,
    Transaction,
    ValidationError,
    get_entry_accounts,
    sanity_check_types,
)

ALLOW_AFTER_CLOSE = (Balance, Document, Note)

ValidationFn = Callable[[Sequence[Directive], Options], list[LedgerError]]


def validate_open_close(
    entries: Sequence[Directive],
    _options_map: Options,
) -> list[LedgerError]:
    errors: list[LedgerError] = []
    open_map: dict[str, Open] = {}
    close_map: dict[str, Close] = {}

    for entry in entries:
        if isinstance(entry, Open):
            if entry.account in open_map:
                errors.append(
                    ValidationError(
                        entry.meta,
                        f'Duplicate open directive for {entry.account}',
                        entry,
                    ),
                )
            else:
                open_map[entry.account] = entry
        elif isinstance(entry, Close):
            if entry.account in close_map:
                errors.append(
                    ValidationError(
                        entry.meta,
                        f'Duplicate close directive for {entry.account}',
                        entry,
                    ),
                )
            else:
                open_entry = open_map.get(entry.account)
                if open_entry is None:
                    errors.append(
                        ValidationError(
                            entry.meta,
                            f'Unopened account {entry.account} is being closed',
                            entry,
                        ),
                    )
                elif entry.date < open_entry.date:
                    errors.append(
                        ValidationError(
                            entry.meta,
                            f'Internal error: closing date for {entry.account} '
                            'appears before opening date',
                            entry,
                        ),
                    )
                close_map[entry.account] = entry

    return errors


def validate_duplicate_balances(
    entries: Sequence[Directive],
    _options_map: Options,
) -> list[LedgerError]:
    errors: list[LedgerError] = []
    balance_entries: dict[tuple[str, str, object], Balance] = {}

    for entry in entries:
        if not isinstance(entry, Balance):
            continue
        key = (entry.account, entry.amount.currency, entry.date)
        previous = balance_entries.get(key)
        if previous is not None:
            if entry.amount != previous.amount:
                errors.append(
                    ValidationError(
                        entry.meta,
                        'Duplicate balance assertion with different amounts',
                        entry,
                    ),
                )
        else:
            balance_entries[key] = entry

    return errors


def validate_duplicate_commodities(
    entries: Sequence[Directive],
    _options_map: Options,
) -> list[LedgerError]:
    errors: list[LedgerError] = []
    seen: set[str] = set()

    for entry in entries:
        if not isinstance(entry, Commodity):
            continue
        if entry.currency in seen:
            errors.append(
                ValidationError(
                    entry.meta,
                    f"Duplicate commodity directives for '{entry.currency}'",
                    entry,
                ),
            )
        else:
            seen.add(entry.currency)

    return errors


def validate_active_accounts(
    entries: Sequence[Directive],
    _options_map: Options,
) -> list[LedgerError]:
    error_pairs: list[tuple[str, Directive]] = []
    active_set: set[str] = set()
    opened_accounts: set[str] = set()

    for entry in entries:
        if isinstance(entry, Open):
            active_set.add(entry.account)
            opened_accounts.add(entry.account)
        elif isinstance(entry, Close):
            active_set.discard(entry.account)
        elif isinstance(entry, Transaction):
            bad: set[str] | None = None
            for posting in entry.postings:
                acct = posting.account
                if acct not in active_set:
                    if bad is None:
                        bad = set()
                    if acct not in bad:
                        bad.add(acct)
                        error_pairs.append((acct, entry))
        else:
            for acct in get_entry_accounts(entry):
                if acct not in active_set:
                    if isinstance(entry, ALLOW_AFTER_CLOSE) and acct in opened_accounts:
                        continue
                    error_pairs.append((acct, entry))

    errors: list[LedgerError] = []
    for acct, entry in error_pairs:
        if acct in opened_accounts:
            message = f"Invalid reference to inactive account '{acct}'"
        else:
            message = f"Invalid reference to unknown account '{acct}'"
        errors.append(ValidationError(entry.meta, message, entry))

    return errors


def validate_currency_constraints(
    entries: Sequence[Directive],
    _options_map: Options,
) -> list[LedgerError]:
    open_currencies: dict[str, set[str]] = {
        entry.account: set(entry.currencies)
        for entry in entries
        if isinstance(entry, Open) and entry.currencies
    }
    if not open_currencies:
        return []

    errors: list[LedgerError] = []
    for entry in entries:
        if not isinstance(entry, Transaction):
            continue
        for posting in entry.postings:
            valid = open_currencies.get(posting.account)
            if valid is not None and posting.units.currency not in valid:
                errors.append(
                    ValidationError(
                        entry.meta,
                        f'Invalid currency {posting.units.currency} '
                        f"for account '{posting.account}'",
                        entry,
                    ),
                )

    return errors


def validate_documents_paths(
    entries: Sequence[Directive],
    _options_map: Options,
) -> list[LedgerError]:
    return [
        ValidationError(entry.meta, 'Invalid relative path for entry', entry)
        for entry in entries
        if isinstance(entry, Document) and not Path(entry.filename).is_absolute()
    ]


def validate_data_types(
    entries: Sequence[Directive],
    options_map: Options,
) -> list[LedgerError]:
    errors: list[LedgerError] = []
    allow_none = bool(options_map['allow_deprecated_none_for_tags_and_links'])
    for entry in entries:
        try:
            sanity_check_types(entry, allow_none)
        except AssertionError as exc:
            errors.append(
                ValidationError(entry.meta, f'Invalid data types: {exc}', entry),
            )
    return errors


def validate_check_transaction_balances(
    entries: Sequence[Directive],
    options_map: Options,
) -> list[LedgerError]:
    errors: list[LedgerError] = []
    for entry in entries:
        if not isinstance(entry, Transaction):
            continue
        postings = entry.postings
        if postings:
            first_cur = postings[0].units.currency
            total = ZERO
            simple = True
            for p in postings:
                if (
                    p.cost is not None
                    or p.price is not None
                    or p.units.currency != first_cur
                    or (
                        p.meta is not None
                        and p.meta.get(interpolate.AUTOMATIC_RESIDUAL)
                    )
                ):
                    simple = False
                    break
                total += p.units.number
            if simple and total == ZERO:
                continue

        residual = interpolate.compute_residual(postings)
        if residual.is_empty():
            continue
        tolerances = interpolate.infer_tolerances(postings, options_map)
        if not residual.is_small(tolerances):
            errors.append(
                ValidationError(
                    entry.meta,
                    f'Transaction does not balance: {residual}',
                    entry,
                ),
            )

    return errors


BASIC_VALIDATIONS: list[ValidationFn] = [
    validate_open_close,
    validate_active_accounts,
    validate_currency_constraints,
    validate_duplicate_balances,
    validate_duplicate_commodities,
    validate_documents_paths,
    validate_check_transaction_balances,
]

HARDCORE_VALIDATIONS: list[ValidationFn] = [validate_data_types]

VALIDATIONS: list[ValidationFn] = BASIC_VALIDATIONS

_FUSED_VALIDATIONS: tuple[ValidationFn, ...] = tuple(BASIC_VALIDATIONS)

_FUSED_TYPES: frozenset[type] = frozenset((
    Transaction, Open, Close, Balance, Commodity, Document, Note,
    Pad, Event, Query, Price, Custom,
))


def _validate_fused(
    entries: Sequence[Directive],
    options_map: Options,
) -> list[LedgerError] | None:
    raw_entries: Sequence[Any] = entries
    open_currencies: dict[str, set[str]] = {}
    fused_types = _FUSED_TYPES
    for entry in raw_entries:
        t = type(entry)
        if t is Open:
            if entry[3]:
                open_currencies[entry[2]] = set(entry[3])
        elif t not in fused_types:
            return None

    oc_errors: list[LedgerError] = []
    open_map: dict[str, Open] = {}
    close_map: dict[str, Close] = {}
    error_pairs: list[tuple[str, Directive]] = []
    active_set: set[str] = set()
    opened_accounts: set[str] = set()
    cur_errors: list[LedgerError] = []
    bal_errors: list[LedgerError] = []
    balance_entries: dict[tuple[str, str, object], Balance] = {}
    com_errors: list[LedgerError] = []
    seen_commodities: set[str] = set()
    doc_errors: list[LedgerError] = []
    txn_errors: list[LedgerError] = []
    check_currencies = bool(open_currencies)
    oc_get = open_currencies.get
    residual_key = interpolate.AUTOMATIC_RESIDUAL
    compute_residual = interpolate.compute_residual
    infer_tolerances = interpolate.infer_tolerances
    zero = ZERO

    cost_type = Cost
    amt_type = Amount

    for entry in raw_entries:
        t = type(entry)
        if t is Transaction:
            postings = entry[7]
            bad: set[str] | None = None
            simple = True
            total = zero
            first_cur: str | None = None
            for p in postings:
                acct = p[0]
                if acct not in active_set:
                    if bad is None:
                        bad = set()
                    if acct not in bad:
                        bad.add(acct)
                        error_pairs.append((acct, entry))
                units = p[1]
                if check_currencies:
                    valid = oc_get(acct)
                    if valid is not None and units[1] not in valid:
                        cur_errors.append(
                            ValidationError(
                                entry[0],
                                f'Invalid currency {units[1]} '
                                f"for account '{acct}'",
                                entry,
                            ),
                        )
                if simple:
                    pmeta = p[5]
                    if pmeta is not None and pmeta.get(residual_key):
                        continue
                    if type(units) is not amt_type:
                        simple = False
                        continue
                    cost = p[2]
                    if cost is not None:
                        if type(cost) is cost_type:
                            w_cur = cost[1]
                            w_num = cost[0] * units[0]
                        else:
                            simple = False
                            continue
                    else:
                        price = p[3]
                        if price is not None:
                            if type(price) is amt_type:
                                w_cur = price[1]
                                w_num = price[0] * units[0]
                            else:
                                simple = False
                                continue
                        else:
                            w_cur = units[1]
                            w_num = units[0]
                    if first_cur is None:
                        first_cur = w_cur
                        total = w_num
                    elif w_cur == first_cur:
                        total += w_num
                    else:
                        simple = False
            if simple and total == zero:
                continue
            residual = compute_residual(postings)
            if residual.is_empty():
                continue
            tolerances = infer_tolerances(postings, options_map)
            if not residual.is_small(tolerances):
                txn_errors.append(
                    ValidationError(
                        entry[0],
                        f'Transaction does not balance: {residual}',
                        entry,
                    ),
                )
            continue

        if t is Open:
            account: str = entry.account
            if account in open_map:
                oc_errors.append(
                    ValidationError(
                        entry.meta,
                        f'Duplicate open directive for {account}',
                        entry,
                    ),
                )
            else:
                open_map[account] = entry
            active_set.add(account)
            opened_accounts.add(account)
            continue

        if t is Close:
            account = entry.account
            if account in close_map:
                oc_errors.append(
                    ValidationError(
                        entry.meta,
                        f'Duplicate close directive for {account}',
                        entry,
                    ),
                )
            else:
                open_entry = open_map.get(account)
                if open_entry is None:
                    oc_errors.append(
                        ValidationError(
                            entry.meta,
                            f'Unopened account {account} is being closed',
                            entry,
                        ),
                    )
                elif entry.date < open_entry.date:
                    oc_errors.append(
                        ValidationError(
                            entry.meta,
                            f'Internal error: closing date for {account} '
                            'appears before opening date',
                            entry,
                        ),
                    )
                close_map[account] = entry
            active_set.discard(account)
            continue

        if t is Balance:
            key = (entry.account, entry.amount.currency, entry.date)
            previous = balance_entries.get(key)
            if previous is not None:
                if entry.amount != previous.amount:
                    bal_errors.append(
                        ValidationError(
                            entry.meta,
                            'Duplicate balance assertion with different amounts',
                            entry,
                        ),
                    )
            else:
                balance_entries[key] = entry
        elif t is Commodity:
            if entry.currency in seen_commodities:
                com_errors.append(
                    ValidationError(
                        entry.meta,
                        f"Duplicate commodity directives for '{entry.currency}'",
                        entry,
                    ),
                )
            else:
                seen_commodities.add(entry.currency)
        elif t is Document and not Path(entry.filename).is_absolute():
            doc_errors.append(
                ValidationError(entry.meta, 'Invalid relative path for entry', entry),
            )

        if t is Pad:
            accts: Iterable[str] = get_entry_accounts(entry)
        elif t is Balance or t is Note or t is Document:
            accts = (entry.account,)
        else:
            continue
        for acct in accts:
            if acct not in active_set:
                if t in ALLOW_AFTER_CLOSE and acct in opened_accounts:
                    continue
                error_pairs.append((acct, entry))

    errors: list[LedgerError] = oc_errors
    for acct, entry in error_pairs:
        if acct in opened_accounts:
            message = f"Invalid reference to inactive account '{acct}'"
        else:
            message = f"Invalid reference to unknown account '{acct}'"
        errors.append(ValidationError(entry.meta, message, entry))
    errors.extend(cur_errors)
    errors.extend(bal_errors)
    errors.extend(com_errors)
    errors.extend(doc_errors)
    errors.extend(txn_errors)
    return errors


def validate(
    entries: Sequence[Directive],
    options_map: Options,
    extra_validations: Sequence[ValidationFn] | None = None,
) -> list[LedgerError]:
    validation_tests = list(VALIDATIONS)
    fused: list[LedgerError] | None = None
    fused_fns = _FUSED_VALIDATIONS
    if len(validation_tests) == len(fused_fns) and all(
        a is b for a, b in zip(validation_tests, fused_fns, strict=True)
    ):
        fused = _validate_fused(entries, options_map)
    if fused is not None:
        errors = fused
        validation_tests = []
    else:
        errors = []
    if extra_validations:
        validation_tests.extend(extra_validations)

    for validation_function in validation_tests:
        errors.extend(validation_function(entries, options_map))
    return errors
