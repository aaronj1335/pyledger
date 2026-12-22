from collections.abc import Callable, Sequence
from pathlib import Path

from .. import interpolate
from ..number import ZERO
from ..types import (
    Balance,
    Close,
    Commodity,
    Directive,
    Document,
    LedgerError,
    Note,
    Open,
    Options,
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


def validate(
    entries: Sequence[Directive],
    options_map: Options,
    extra_validations: Sequence[ValidationFn] | None = None,
) -> list[LedgerError]:
    validation_tests = list(VALIDATIONS)
    if extra_validations:
        validation_tests.extend(extra_validations)

    errors: list[LedgerError] = []
    for validation_function in validation_tests:
        errors.extend(validation_function(entries, options_map))
    return errors
