import ast
import re
from collections.abc import Callable, Iterator, Sequence
from typing import Any, NamedTuple

from ..types import (
    CURRENCY_RE,
    Balance,
    Commodity,
    Directive,
    LedgerError,
    Meta,
    Open,
    Options,
    Price,
    Transaction,
    new_metadata,
)

__plugins__ = ('validate_commodity_directives',)

PRICE_CONTEXT = 'Price Directive Context'
METADATA_CONTEXT = 'Metadata Value Context'
ANONYMOUS = frozenset({PRICE_CONTEXT, METADATA_CONTEXT})


class ConfigError(NamedTuple):
    source: Meta
    message: str
    entry: Directive | None


class CheckCommodityError(NamedTuple):
    source: Meta
    message: str
    entry: Directive | None


def _get_commodity_map_ex(
    entries: Sequence[Directive],
    metadata: bool = False,
) -> tuple[set[tuple[str, str]], dict[str, Commodity]]:
    ignore = frozenset({'filename', 'lineno', '__automatic__'})
    regexp = re.compile(CURRENCY_RE)

    def currencies_in_meta(obj: Any) -> Iterator[str]:
        if obj.meta is not None:
            for key, value in obj.meta.items():
                if (
                    isinstance(value, str)
                    and key not in ignore
                    and regexp.fullmatch(value)
                ):
                    yield value

    commodities_map: dict[str, Commodity] = {}
    occurrences: set[tuple[str, str]] = set()
    for entry in entries:
        if isinstance(entry, Commodity):
            commodities_map[entry.currency] = entry
        elif isinstance(entry, Open):
            if entry.currencies:
                occurrences.update(
                    (entry.account, currency) for currency in entry.currencies
                )
        elif isinstance(entry, Transaction):
            for posting in entry.postings:
                occurrences.add((posting.account, posting.units.currency))
                if posting.cost is not None:
                    occurrences.add((posting.account, posting.cost.currency))
                if posting.price is not None:
                    occurrences.add((posting.account, posting.price.currency))
                if metadata:
                    occurrences.update(
                        (posting.account, currency)
                        for currency in currencies_in_meta(posting)
                    )
        elif isinstance(entry, Balance):
            occurrences.add((entry.account, entry.amount.currency))
        elif isinstance(entry, Price):
            occurrences.add((PRICE_CONTEXT, entry.currency))
            occurrences.add((PRICE_CONTEXT, entry.amount.currency))

        if metadata:
            occurrences.update(
                (METADATA_CONTEXT, currency) for currency in currencies_in_meta(entry)
            )

    return occurrences, commodities_map


def validate_commodity_directives(
    entries: Sequence[Directive],
    _options_map: Options,
    config_str: str | None = None,
) -> tuple[list[Directive], list[LedgerError]]:
    errors: list[LedgerError] = []

    if config_str:
        config_obj = ast.literal_eval(config_str)
        if not isinstance(config_obj, dict):
            errors.append(
                ConfigError(
                    new_metadata('<commodity_attr>', 0),
                    'Invalid configuration for check_commodity plugin; skipping.',
                    None,
                ),
            )
            return list(entries), errors
    else:
        config_obj = {}

    ignore_map: dict[Callable[[str], Any], Callable[[str], Any]] = {}
    for key, value in config_obj.items():
        kv: list[Callable[[str], Any]] = []
        for pattern in (key, value):
            try:
                kv.append(re.compile(pattern).match)
            except re.error:
                meta = new_metadata('<check_commodity>', 0)
                errors.append(
                    CheckCommodityError(
                        meta,
                        f"Invalid regexp: '{value}' for {key}",
                        None,
                    ),
                )
        if len(kv) == 2:
            ignore_map[kv[0]] = kv[1]

    occurrences, commodity_map = _get_commodity_map_ex(entries, metadata=False)

    issued: set[str] = set()
    ignored: set[str] = set()
    anonymous: set[tuple[str, str]] = set()
    for context, currency in sorted(occurrences):
        if context in ANONYMOUS:
            anonymous.add((context, currency))
            continue
        if currency in commodity_map or currency in issued:
            continue
        if any(
            context_re(context) and currency_re(currency)
            for context_re, currency_re in ignore_map.items()
        ):
            ignored.add(currency)
            continue
        meta = new_metadata('<check_commodity>', 0)
        errors.append(
            CheckCommodityError(
                meta,
                f"Missing Commodity directive for '{currency}' in '{context}'",
                None,
            ),
        )
        issued.add(currency)

    for context, currency in sorted(anonymous):
        if currency in commodity_map or currency in issued or currency in ignored:
            continue
        meta = new_metadata('<check_commodity>', 0)
        errors.append(
            CheckCommodityError(
                meta,
                f"Missing Commodity directive for '{currency}' in '{context}'",
                None,
            ),
        )

    return list(entries), errors
