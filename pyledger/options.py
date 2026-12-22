import re
from collections.abc import Callable
from decimal import Decimal
from typing import Any, NamedTuple

from . import account
from .account import DEFAULT_ACCOUNT_TYPES, AccountTypes
from .display_context import DisplayContext
from .number import D
from .types import Booking, Options


def options_validate_processing_mode(value: str) -> str:
    if value not in {'raw', 'default'}:
        raise ValueError(f"Invalid value '{value}'")
    return value


def options_validate_plugin(value: str) -> tuple[str, str | None]:
    match = re.match(r'(.*):(.*)', value)
    if match:
        return (match.group(1), match.group(2))
    return (value, None)


def options_validate_tolerance(value: str) -> Decimal:
    return D(value)


def options_validate_tolerance_map(value: str) -> tuple[str, Decimal]:
    match = re.match(r'(.*):([\d\.]+)', value)
    if not match:
        raise ValueError(f"Invalid value '{value}'")
    currency, tolerance_str = match.groups()
    return (currency, D(tolerance_str))


def options_validate_boolean(value: str) -> bool:
    return value.lower() in {'1', 'true', 'yes'}


def options_validate_insert_pythonpath(value: str) -> bool:
    if options_validate_boolean(value):
        raise ValueError("Option 'insert_pythonpath' is disabled for security")
    return False


def options_validate_booking_method(value: str) -> Booking:
    try:
        return Booking[value]
    except KeyError as exc:
        raise ValueError(str(exc)) from exc


def options_validate_root_account(value: str) -> str:
    if not account.is_valid_root(value):
        raise ValueError(f'Invalid root account name: {value!r}')
    return value


def options_validate_leaf_account(value: str) -> str:
    if not account.is_valid_leaf(value):
        raise ValueError(f'Invalid leaf account name: {value!r}')
    return value


class OptDesc(NamedTuple):
    name: str
    default_value: Any
    converter: Callable[[str], Any] | None = None
    deprecated: str = ''
    alias: str | None = None


_TYPES = DEFAULT_ACCOUNT_TYPES

_OPTION_LIST: tuple[OptDesc, ...] = (
    OptDesc('filename', None),
    OptDesc('include', []),
    OptDesc('input_hash', ''),
    OptDesc('dcontext', DisplayContext()),
    OptDesc('commodities', set()),
    OptDesc('plugin', [], converter=options_validate_plugin),
    OptDesc('title', 'Beancount'),
    OptDesc('name_assets', _TYPES.assets, converter=options_validate_root_account),
    OptDesc(
        'name_liabilities',
        _TYPES.liabilities,
        converter=options_validate_root_account,
    ),
    OptDesc('name_equity', _TYPES.equity, converter=options_validate_root_account),
    OptDesc('name_income', _TYPES.income, converter=options_validate_root_account),
    OptDesc(
        'name_expenses', _TYPES.expenses, converter=options_validate_root_account,
    ),
    OptDesc(
        'account_previous_balances',
        'Opening-Balances',
        converter=options_validate_leaf_account,
    ),
    OptDesc(
        'account_previous_earnings',
        'Earnings:Previous',
        converter=options_validate_leaf_account,
    ),
    OptDesc(
        'account_previous_conversions',
        'Conversions:Previous',
        converter=options_validate_leaf_account,
    ),
    OptDesc(
        'account_current_earnings',
        'Earnings:Current',
        converter=options_validate_leaf_account,
    ),
    OptDesc(
        'account_current_conversions',
        'Conversions:Current',
        converter=options_validate_leaf_account,
    ),
    OptDesc(
        'account_unrealized_gains',
        'Earnings:Unrealized',
        converter=options_validate_leaf_account,
    ),
    OptDesc('account_rounding', None, converter=options_validate_leaf_account),
    OptDesc('conversion_currency', 'NOTHING'),
    OptDesc('display_precision', {}, converter=options_validate_tolerance_map),
    OptDesc('inferred_tolerance_default', {}, converter=options_validate_tolerance_map),
    OptDesc('tolerance_multiplier', D('0.5'), converter=D),
    OptDesc(
        'inferred_tolerance_multiplier',
        D('0.5'),
        converter=D,
        deprecated="Renamed to 'tolerance_multiplier'.",
        alias='tolerance_multiplier',
    ),
    OptDesc('infer_tolerance_from_cost', False, converter=options_validate_boolean),
    OptDesc('documents', []),
    OptDesc('operating_currency', []),
    OptDesc('render_commas', False, converter=options_validate_boolean),
    OptDesc(
        'plugin_processing_mode',
        'default',
        converter=options_validate_processing_mode,
    ),
    OptDesc('long_string_maxlines', 64),
    OptDesc(
        'booking_method',
        Booking.STRICT,
        converter=options_validate_booking_method,
    ),
    OptDesc(
        'allow_pipe_separator',
        False,
        converter=options_validate_boolean,
        deprecated='Allowing pipe separator temporarily; this will go away eventually.',
    ),
    OptDesc(
        'allow_deprecated_none_for_tags_and_links',
        False,
        converter=options_validate_boolean,
        deprecated='Allowing None for tags and link will go away eventually.',
    ),
    OptDesc('use_precise_interpolation', False, converter=options_validate_boolean),
    OptDesc(
        'insert_pythonpath', False, converter=options_validate_insert_pythonpath,
    ),
)

OPTIONS: dict[str, OptDesc] = {desc.name: desc for desc in _OPTION_LIST}
OPTIONS_DEFAULTS: Options = {desc.name: desc.default_value for desc in _OPTION_LIST}
READ_ONLY_OPTIONS: frozenset[str] = frozenset({'filename', 'plugin'})


def default_options() -> Options:
    opts = OPTIONS_DEFAULTS.copy()
    opts['include'] = []
    opts['dcontext'] = DisplayContext()
    opts['commodities'] = set()
    opts['plugin'] = []
    opts['display_precision'] = {}
    opts['inferred_tolerance_default'] = {}
    opts['documents'] = []
    opts['operating_currency'] = []
    return opts


def get_account_types(options: Options) -> AccountTypes:
    return AccountTypes(
        options['name_assets'],
        options['name_liabilities'],
        options['name_equity'],
        options['name_income'],
        options['name_expenses'],
    )


def get_previous_accounts(options: Options) -> tuple[str, str, str]:
    equity = options['name_equity']
    return (
        account.join(equity, options['account_previous_earnings']),
        account.join(equity, options['account_previous_balances']),
        account.join(equity, options['account_previous_conversions']),
    )


def get_current_accounts(options: Options) -> tuple[str, str]:
    equity = options['name_equity']
    return (
        account.join(equity, options['account_current_earnings']),
        account.join(equity, options['account_current_conversions']),
    )
